"""推荐主链路：先校验和过滤，再用证据生成说明。"""

from __future__ import annotations

import math
from datetime import datetime, timedelta

from app.catalog import PILOT_CITY, KnowledgeBase, get_kb, yuan
from app.nlu import parse_message
from app.schema import new_trace_id, validate_and_repair
from app.session import (
    CST,
    MEMORY,
    MemoryStore,
    Session,
    constraint_signature,
    empty_slots,
    now_cst,
    slots_public,
)
from app.tools import ToolError, ToolGateway

WELCOME = (
    "你好，我可以帮你找附近餐厅、挑团购套餐、比较评价和查路线。"
    "你想在哪个区域消费？也可以告诉我人数、预算和偏好，例如“三里屯附近，两人吃饭，人均 100，不吃辣”。"
)
DEMO_NOTICE = "已维护演示数据，来源 DEMO，不是抖音实时库存、成交价或官方榜单。"
WEIGHTS = {"preference": 0.35, "distance": 0.25, "rating": 0.25, "package": 0.15}


def handle_turn(
    session: Session,
    text: str,
    *,
    kb: KnowledgeBase | None = None,
    memory: MemoryStore | None = None,
    now: datetime | None = None,
) -> dict:
    kb = kb or get_kb()
    memory = memory or MEMORY
    now = now or now_cst()
    if now.tzinfo is None:
        now = now.replace(tzinfo=CST)
    trace_id = new_trace_id()
    session.remember("user", text)
    parsed = parse_message(text, session.slots, kb, bool(session.candidates))

    if parsed.clear_session:
        session.reset_conversation()
        return _emit(
            _base(trace_id, "reset", "ok", "当前会话已清空。已保存的长期偏好还在，输入「删除偏好」就会移除。", session),
            session,
            kb,
        )

    if parsed.delete_long_term:
        saved = set(memory.long_term_for(session.user_id).preferences)
        memory.long_term_for(session.user_id).wipe()
        session.slots["exclusions"] = [item for item in session.slots["exclusions"] if _label_of_exclusion(item) not in saved]
        session.slots["preferences"] = [item for item in session.slots["preferences"] if _label_of_preference(item) not in saved]
        return _emit(
            _base(trace_id, "delete_preference", "ok", "长期偏好已删除。新的会话不会再读取这些偏好。", session),
            session,
            kb,
        )

    applied = []
    if not session.long_term_applied:
        applied = memory.apply_long_term(session)
        session.long_term_applied = True

    before = constraint_signature(session.slots)
    notes: list[str] = []
    if parsed.intent != "faq":
        notes = _apply_updates(session, parsed)
    if parsed.intent != "faq" and session.slots["wants_nearby"] and not session.slots["radius_m"]:
        session.slots["radius_m"] = 3000
        notes.append("你说了附近但没有写距离，这次按 3 公里计算。")
    if parsed.relative_cheaper and "budget_value" not in parsed.updates:
        cheaper = _apply_cheaper(session)
        if cheaper:
            notes.append(cheaper)
        else:
            return _ask(session, trace_id, "find_store", "想再便宜一些的话，直接告诉我新的人均或总价。我不会自己猜一个金额。", ["人均 80", "总价 300"])
    if parsed.clear_shown:
        session.shown_ids = []
        notes.append("已取消刚才排除的门店。")
    changed = constraint_signature(session.slots) != before

    if parsed.save_long_term:
        labels = preference_labels(session.slots)
        if labels:
            memory.long_term_for(session.user_id).save(labels, now)
            notes.append("已按你的同意保存偏好。定位不会写入长期偏好。")
        elif parsed.intent == "save_preference":
            return _ask(session, trace_id, "save_preference", "要我记住哪一项？例如不吃辣、不吃海鲜或带小孩。定位不会被记住。", ["记住我不吃辣"])

    if applied:
        notes.append("已读取你同意保存的偏好：" + "、".join(applied) + "。")

    if parsed.updates.get("location_ambiguous"):
        options = parsed.updates["location_ambiguous"]
        return _ask(session, trace_id, "clarify", "有多个同名地点，请选一个：" + "、".join(options) + "。", options[:4])

    if session.slots["budget_value"] is not None and session.slots["budget_type"] is None:
        people = session.slots["people"]
        people_text = f" {people} 人的" if people else " "
        return _ask(
            session,
            trace_id,
            "clarify",
            f"你说的 {session.slots['budget_value']} 元，是{people_text}总价，还是人均？我不会沿用之前的预算口径。",
            ["是总价", "是人均"],
        )

    if parsed.updates.get("budget_confirm") and session.slots["budget_value"] is None:
        kind = "总价" if session.slots["budget_type"] == "total" else "人均"
        return _ask(session, trace_id, "clarify", f"好，按{kind}理解。金额是多少？", [])

    tools = ToolGateway(kb, session.tool_faults)
    intent = parsed.intent

    if intent == "greeting":
        extra = "当前条件还保留着。" if _has_any_slot(session.slots) else ""
        return _emit(_base(trace_id, "greeting", "ok", WELCOME + extra, session, suggestions=_examples()), session, kb)

    if intent == "feedback" and not changed:
        session.feedback.append({"text": text, "store_id": session.selected_store_id, "at": now.isoformat()})
        return _emit(
            _base(
                trace_id,
                "feedback",
                "ok",
                "我记下了这条反馈，只保存在当前会话。如果要跨会话记住忌口，请明确说「记住我不吃辣」。",
                session,
                suggestions=["记住我不吃辣", "换几家"],
            ),
            session,
            kb,
        )

    if intent == "faq":
        return _emit(_answer_faq(session, text, kb, trace_id, notes), session, kb)

    if intent == "ranking":
        return _emit(_answer_ranking(session, text, kb, tools, trace_id, notes), session, kb)

    if intent == "compare":
        return _emit(_answer_compare(session, text, kb, trace_id, notes), session, kb)

    if intent in {"package", "route"} and not changed:
        return _emit(_answer_followup(session, parsed, kb, tools, trace_id, notes, now), session, kb)

    if intent == "unknown" and not _ready(session.slots):
        return _ask(session, trace_id, "clarify", WELCOME, _examples())

    missing = _missing(session.slots)
    if missing and intent in {"find_store", "more", "unknown", "package", "feedback"}:
        return _ask(session, trace_id, "clarify", missing, _missing_suggestions(session.slots))

    if parsed.intent == "feedback":
        session.feedback.append({"text": text, "store_id": session.selected_store_id, "at": now.isoformat()})

    exclude_ids = set(session.shown_ids) if parsed.exclude_shown else set()
    previous_id = session.selected_store_id
    if changed and parsed.ordinal and intent in {"package", "route"}:
        notes.append("条件已经变了，之前的序号不再沿用。")
    result = _recommend(session, kb, tools, trace_id, notes, now, exclude_ids, previous_id, parsed.secondary_intent == "route" or intent == "route")
    return _emit(result, session, kb)


def preference_labels(slots: dict) -> list[str]:
    labels = []
    if "spicy" in slots["exclusions"]:
        labels.append("不吃辣")
    if "seafood" in slots["exclusions"]:
        labels.append("不吃海鲜")
    if "kid" in slots["preferences"]:
        labels.append("带小孩")
    if "date" in slots["preferences"]:
        labels.append("约会")
    return labels


def _label_of_exclusion(value: str) -> str:
    return {"spicy": "不吃辣", "seafood": "不吃海鲜"}.get(value, value)


def _label_of_preference(value: str) -> str:
    return {"kid": "带小孩", "date": "约会"}.get(value, value)


def _apply_updates(session: Session, parsed) -> list[str]:
    slots = session.slots
    updates = parsed.updates
    notes: list[str] = []
    old_city = slots["city"]
    new_city = updates.get("city")
    if parsed.clear_budget:
        slots["budget_value"] = None
        slots["budget_type"] = None
        notes.append("已取消预算限制。")
    if parsed.clear_exclusions:
        slots["exclusions"] = []
    for item in parsed.remove_exclusions:
        if item in slots["exclusions"]:
            slots["exclusions"].remove(item)
            notes.append("已取消「不吃辣」这个硬约束。")
    if parsed.clear_subcategory:
        slots["subcategory"] = None
    if new_city and old_city and new_city != old_city:
        slots["location"] = None
        slots["radius_m"] = None
        slots["wants_nearby"] = False
        session.candidates = []
        session.shown_ids = []
        session.selected_store_id = None
        session.selected_package_id = None
        notes.append(f"已切换到{new_city}，原来的位置、候选和路线已清除，预算和忌口还在。")
    for key in ("city", "location", "category", "subcategory", "people", "visit_time"):
        if key in updates and updates[key] is not None:
            slots[key] = updates[key]
    if "radius_m" in updates:
        slots["radius_m"] = updates["radius_m"]
    if updates.get("wants_nearby"):
        slots["wants_nearby"] = True
    if updates.get("budget_confirm"):
        if "budget_value" in updates:
            slots["budget_value"] = updates["budget_value"]
        slots["budget_type"] = updates["budget_confirm"]
    elif "budget_value" in updates:
        slots["budget_value"] = updates["budget_value"]
        slots["budget_type"] = None if updates.get("budget_ambiguous") else updates.get("budget_type")
    _add_unique(slots["exclusions"], updates.get("exclusions_add"))
    _add_unique(slots["preferences"], updates.get("preferences_add"))
    return notes


def _apply_cheaper(session: Session) -> str | None:
    slots = session.slots
    if slots["budget_type"] == "per_person" and slots["budget_value"]:
        slots["budget_value"] = max(30, int(slots["budget_value"]) - 20)
        return f"已把人均预算下调 20 元，现在是 {slots['budget_value']} 元。"
    if slots["budget_type"] == "total" and slots["budget_value"]:
        slots["budget_value"] = max(50, int(int(slots["budget_value"]) * 0.9))
        return f"已把总价预算下调一成，现在是 {slots['budget_value']} 元。"
    return None


def _add_unique(bucket: list, items: list | None) -> None:
    for item in items or []:
        if item not in bucket:
            bucket.append(item)


def _has_any_slot(slots: dict) -> bool:
    return any(slots.get(key) not in (None, [], False, "") for key in ("city", "location", "category", "people", "budget_value", "exclusions", "preferences"))


def _ready(slots: dict) -> bool:
    return _missing(slots) is None


def _missing(slots: dict) -> str | None:
    if slots.get("budget_value") is not None and not slots.get("budget_type"):
        return "预算口径还不明确。"
    if slots.get("wants_nearby") and not slots.get("location"):
        return "你想在哪个商圈附近找？可以输入三里屯、国贸或望京。不开启定位也可以。"
    if not slots.get("city") and not slots.get("location"):
        return "你想在哪个区域消费？可以输入城市和商圈，定位不是必须的。"
    if not slots.get("category"):
        return "想找餐饮，还是休闲娱乐？"
    if slots.get("budget_type") == "total" and not slots.get("people"):
        return "总价需要知道人数，才能判断套餐能不能用。你们几位？"
    return None


def _missing_suggestions(slots: dict) -> list[str]:
    if not slots.get("location") and not slots.get("city"):
        return ["三里屯附近，两人吃饭，人均 100，不吃辣", "国贸附近的休闲"]
    if not slots.get("category"):
        area = slots.get("location") or slots.get("city") or "三里屯"
        return [f"{area}附近的餐饮", f"{area}附近的休闲娱乐"]
    if slots.get("budget_type") == "total" and not slots.get("people"):
        return ["4 个人", "2 个人"]
    return _examples()


def _examples() -> list[str]:
    return [
        "三里屯附近，两人吃饭，人均 100，不吃辣",
        "四人聚餐，套餐总价不超 300",
        "附近适合约会的休闲店，怎么去",
    ]


def _recommend(session, kb, tools, trace_id, notes, now, exclude_ids, previous_id, with_route: bool) -> dict:
    slots = session.slots
    if slots.get("city") and slots["city"] != PILOT_CITY:
        payload = _base(
            trace_id,
            "find_store",
            "no_result",
            f"首期试点只维护了{PILOT_CITY}的门店，{slots['city']}没有可推荐的数据。预算和忌口已保留。",
            session,
            suggestions=["三里屯附近，两人吃饭，人均 100"],
            notices=notes,
        )
        payload["trace"]["tools"] = tools.events
        return payload

    origin = _origin(kb, slots)
    radius = slots.get("radius_m") if (slots.get("wants_nearby") or slots.get("radius_m")) and origin else None
    map_down = False
    ranked = []
    skipped_conflict = 0
    for store in kb.on_stores():
        if store["store_id"] in exclude_ids:
            continue
        if not _store_matches(store, slots, kb, now):
            if store["price_conflict"] and _store_matches(store, slots, kb, now, ignore_conflict=True):
                skipped_conflict += 1
            continue
        distance = None
        if origin and not map_down:
            try:
                distance = tools.distance(origin, store)
            except ToolError:
                map_down = True
                distance = None
        if radius is not None and not map_down:
            if distance is None or distance["distance_m"] > radius:
                continue
        elif slots.get("location") and not radius:
            if store["business_area"] != slots["location"]:
                continue
        elif map_down and slots.get("location"):
            if store["business_area"] != slots["location"]:
                continue
        ranked.append((store, distance))

    if radius is not None and not map_down:
        ranked = [item for item in ranked if item[1] and item[1]["distance_m"] <= radius]

    scored = []
    for store, distance in ranked:
        score, detail = _score(store, slots, distance, radius, kb, now)
        scored.append((score, distance["distance_m"] if distance else 10**12, store["store_id"], store, distance, detail))
    top = sorted(scored, key=lambda item: (-item[0], item[1], item[2]))[:3]

    if not top:
        return _no_result(session, trace_id, notes, tools, skipped_conflict, map_down)

    recommendations = []
    evidence_ids = []
    for store, distance, detail in [(item[3], item[4], item[5]) for item in top]:
        card, evid = _card(store, slots, distance, detail, kb, now, map_down)
        recommendations.append(card)
        evidence_ids.extend(evid)

    new_ids = [item["store_id"] for item in recommendations]
    if exclude_ids:
        session.shown_ids = list(dict.fromkeys([*session.shown_ids, *new_ids]))
    else:
        session.shown_ids = list(new_ids)
    session.candidates = list(new_ids)
    session.list_version += 1

    lead = _lead(slots, len(recommendations), map_down, notes)
    if any(item["rating_text"] == "评分暂无可靠信息" for item in recommendations):
        lead += "有的店没有评分，排序时去掉了这项权重，没有把缺失当成 0 分。"
    old_name = None
    if previous_id and previous_id not in new_ids:
        old = kb.get_store(previous_id)
        old_name = old["branch_name"] if old else previous_id
        lead += f"之前看的「{old_name}」不符合现在的人数、预算或忌口，所以没有留在这轮列表里。"
        session.selected_store_id = None
    elif previous_id in new_ids:
        session.selected_store_id = previous_id

    status = "partial" if map_down or (not origin and not slots.get("location")) else "ok"
    suggestions = ["比较前两家", "换几家"]
    if len(new_ids) >= 2:
        suggestions.insert(0, "第二家有团购吗")
        suggestions.insert(1, "第二家怎么去")
    if slots.get("budget_type") == "per_person" and slots.get("budget_value"):
        suggestions.append(f"便宜一点，人均 {max(30, int(slots['budget_value']) - 20)}")

    payload = _base(trace_id, "find_store", status, lead, session, recommendations=recommendations, suggestions=suggestions, notices=notes)
    payload["trace"]["tools"] = tools.events
    payload["trace"]["evidence_ids"] = evidence_ids
    payload["trace"]["candidate_count"] = len(scored)
    payload["trace"]["degraded"] = map_down
    if with_route:
        _attach_route(payload, session, kb, tools, origin, previous_id if previous_id in new_ids else None, old_name)
    return payload


def _store_matches(store: dict, slots: dict, kb: KnowledgeBase, now: datetime, ignore_conflict: bool = False) -> bool:
    if store["status"] != "on":
        return False
    if store["city"] != PILOT_CITY:
        return False
    if slots.get("city") and slots["city"] != store["city"]:
        return False
    if slots.get("category") and store["category"] != slots["category"]:
        return False
    if slots.get("subcategory") and store["subcategory"] != slots["subcategory"]:
        return False
    if "spicy" in slots.get("exclusions", []) and store["spicy_level"] in {"medium", "high"}:
        return False
    if "seafood" in slots.get("exclusions", []) and store["seafood"]:
        return False
    if store["price_conflict"] and not ignore_conflict:
        return False
    people = slots.get("people")
    if people and store["capacity_max"] and people > store["capacity_max"]:
        return False
    if people and store["capacity_min"] and people < store["capacity_min"]:
        return False
    budget = slots.get("budget_value")
    budget_type = slots.get("budget_type")
    if budget and budget_type == "per_person" and store["price_min_fen"] > int(budget) * 100:
        return False
    if budget and budget_type == "total":
        party = people or 0
        if store["category"] == "dining":
            if not any(_package_fits(package, slots, now) for package in kb.packages_of(store["store_id"])):
                return False
        elif party and store["price_min_fen"] * party > int(budget) * 100:
            return False
    return True


def _package_alive(package: dict, today: str) -> bool:
    return package["status"] == "on" and package["valid_until"] >= today


def _package_fits(package: dict, slots: dict, now: datetime) -> bool:
    today = now.date().isoformat()
    if not _package_alive(package, today):
        return False
    people = slots.get("people")
    if people and not (package["party_min"] <= people <= package["party_max"]):
        return False
    if slots.get("visit_time") == "weekend" and package["weekend_blocked"]:
        return False
    budget = slots.get("budget_value")
    budget_type = slots.get("budget_type")
    if budget and budget_type == "total" and package["price_fen"] > int(budget) * 100:
        return False
    if budget and budget_type == "per_person":
        divisor = people or package["party_min"] or 1
        if package["price_fen"] > int(budget) * 100 * divisor:
            return False
    return True


def _score(store, slots, distance, radius, kb, now) -> tuple[float, dict]:
    weights = dict(WEIGHTS)
    parts = {}
    if slots.get("preferences"):
        value = 0.45
        if "date" in slots["preferences"]:
            value += 0.35 if store["date_friendly"] else -0.25
        if "kid" in slots["preferences"]:
            value += 0.35 if store["kid_friendly"] else -0.35
        parts["preference"] = max(0.0, min(1.0, value))
    else:
        weights.pop("preference")
    if distance and radius:
        parts["distance"] = max(0.0, 1 - distance["distance_m"] / max(radius, 1))
    elif distance:
        parts["distance"] = max(0.0, 1 - min(distance["distance_m"], 8000) / 8000)
    else:
        weights.pop("distance")
    rating = _rating_component(store)
    if rating is None:
        weights.pop("rating")
    else:
        parts["rating"] = rating
    packages = kb.packages_of(store["store_id"])
    if store["category"] != "dining" or not packages:
        weights.pop("package")
    else:
        fits = [package for package in packages if _package_fits(package, slots, now)]
        parts["package"] = 1.0 if fits else 0.25
    total_weight = sum(weights.values()) or 1
    score = sum(parts[key] * weights[key] for key in parts) / total_weight
    return score, {"parts": {key: round(value, 3) for key, value in parts.items()}, "weights": weights, "total": round(score, 3)}


def _rating_component(store: dict) -> float | None:
    ratings = store.get("ratings") or []
    if not ratings:
        return None
    best = max(ratings, key=lambda item: item["review_count"])
    credibility = min(1.0, math.log10(best["review_count"] + 1) / 4)
    return (best["rating_value"] / best["rating_scale"]) * credibility


def _card(store, slots, distance, detail, kb, now, map_down: bool) -> tuple[dict, list[str]]:
    evidence_ids = list(store.get("evidence_ids") or [])
    package, package_notes, package_evidence = _best_package(store, slots, kb, now)
    evidence_ids.extend(package_evidence)
    ratings = store.get("ratings") or []
    if ratings:
        rating_text = "；".join(
            f"{item['platform']} {item['rating_value']:.1f}/{item['rating_scale']}，{item['review_count']} 条，{item['period']}"
            for item in ratings
        )
    else:
        rating_text = "评分暂无可靠信息"
    if map_down or distance is None:
        distance_text = "距离暂不可用"
        distance_type = None
        distance_m = None
    else:
        distance_text = distance["text"]
        distance_type = "straight_line"
        distance_m = distance["distance_m"]
    price_text = _price_text(store)
    stale = _is_stale(store.get("updated_at"), now)
    reason = _reason(store, price_text, rating_text, distance_text, package, stale, slots)
    category = "餐饮" if store["category"] == "dining" else "休闲娱乐"
    card = {
        "store_id": store["store_id"],
        "name": store["branch_name"],
        "category": f"{category} / {store['subcategory']}",
        "business_area": store["business_area"],
        "address": store["address"],
        "price_text": price_text,
        "price_basis": "人均" if store["price_basis"] == "per_person" else store["price_basis"],
        "rating_text": rating_text,
        "ratings": [
            {
                "platform": item["platform"],
                "rating_value": item["rating_value"],
                "rating_scale": item["rating_scale"],
                "review_count": item["review_count"],
                "period": item["period"],
            }
            for item in ratings
        ],
        "distance_text": distance_text,
        "distance_type": distance_type,
        "distance_m": distance_m,
        "reason": reason,
        "package": package,
        "package_text": package_notes,
        "info_time": store.get("updated_at"),
        "freshness": "needs_review" if stale else "fresh",
        "source": "DEMO",
        "evidence_ids": evidence_ids,
        "score_detail": detail,
        "missing_fields": ["rating"] if not ratings else [],
        "hours": store["hours"],
        "kid_friendly": store["kid_friendly"],
        "date_friendly": store["date_friendly"],
    }
    return card, evidence_ids


def _best_package(store, slots, kb, now) -> tuple[dict | None, str, list[str]]:
    packages = kb.packages_of(store["store_id"])
    if not packages:
        return None, "暂无已核实套餐。购买链接未接入授权渠道。", []
    today = now.date().isoformat()
    alive = [package for package in packages if _package_alive(package, today)]
    expired = len(packages) - len(alive)
    fitting = [package for package in alive if _package_fits(package, slots, now)]
    chosen = sorted(fitting or [], key=lambda item: item["price_fen"])
    if not chosen:
        text = "没有同时满足当前人数、预算和有效期的套餐。"
        if expired:
            text += f"另有 {expired} 个过期套餐，未推荐。"
        if alive and not fitting:
            text += "还有未过期套餐不符合当前人数或预算。"
        text += "购买链接未接入授权渠道。"
        return None, text, []
    package = chosen[0]
    limits = _package_limits(package)
    text = f"{package['name']}，总价 {yuan(package['price_fen'])} 元，适用 {package['party_min']}–{package['party_max']} 人。{'；'.join(limits)}。购买链接未接入授权渠道。"
    if expired:
        text += f"另有 {expired} 个过期套餐，未推荐。"
    return (
        {
            "package_id": package["package_id"],
            "name": package["name"],
            "price_text": f"总价 {yuan(package['price_fen'])} 元",
            "party_text": f"适用 {package['party_min']}–{package['party_max']} 人",
            "limits": limits,
            "valid_until": package["valid_until"],
            "purchase_url": None,
            "evidence_ids": package.get("evidence_ids") or [],
        },
        text,
        list(package.get("evidence_ids") or []),
    )


def _package_limits(package: dict) -> list[str]:
    limits = []
    limits.append("需要预约" if package["reservation_required"] else "条款未要求预约")
    if package["surcharge_note"]:
        limits.append(package["surcharge_note"])
    else:
        limits.append("附加费未核实，待确认，不代表免费")
    if package["weekend_blocked"]:
        limits.append("周末及法定节假日不可用")
    limits.append(f"有效期至 {package['valid_until']}")
    return limits


def _price_text(store: dict) -> str:
    if store["price_conflict"]:
        return "价格来源冲突，待核实"
    return f"人均 {yuan(store['price_min_fen'])}–{yuan(store['price_max_fen'])} 元"


def _reason(store, price_text, rating_text, distance_text, package, stale, slots) -> str:
    bits = [f"{store['branch_name']}在{store['business_area']}，{store['subcategory']}。", price_text + "。", distance_text + "。"]
    if rating_text == "评分暂无可靠信息":
        bits.append("评分暂无可靠信息，这项不参与排序。")
    else:
        bits.append("评分按平台分开列出：" + rating_text + "。")
    if "spicy" in slots.get("exclusions", []) and store["spicy_level"] == "none":
        bits.append("已按不吃辣排除中辣和重辣门店，这家标注为不辣。")
    if package:
        bits.append("可核验套餐：" + package["name"] + "，" + package["price_text"] + "。")
    if stale:
        bits.append("价格或规则已超过 24 小时未复核。")
    bits.append("以上均来自演示知识库，不是实时成交价。")
    return "".join(bits)


def _lead(slots, count: int, map_down: bool, notes: list[str]) -> str:
    bits = [f"按{_constraint_text(slots)}筛选，下面 {count} 家都满足这些硬约束。"]
    if map_down:
        bits.append("地图工具不可用，距离暂不可用，只保留该商圈里的门店和地址。")
    elif not slots.get("location"):
        bits.append("没有具体商圈，这次没有按距离过滤，也不能计算附近距离。")
    elif slots.get("radius_m") and slots.get("wants_nearby"):
        bits.append(f"附近按 {int(slots['radius_m']) / 1000:g} 公里内的直线距离筛选。")
    if notes:
        bits.append("".join(notes))
    return "".join(bits)


def _constraint_text(slots: dict) -> str:
    parts = []
    if slots.get("city"):
        parts.append(slots["city"])
    if slots.get("location"):
        parts.append(slots["location"])
    if slots.get("radius_m") and slots.get("wants_nearby"):
        parts.append(f"{int(slots['radius_m']) / 1000:g} 公里")
    if slots.get("category") == "dining":
        parts.append("餐饮")
    elif slots.get("category") == "entertainment":
        parts.append("休闲娱乐")
    if slots.get("subcategory"):
        parts.append(slots["subcategory"])
    if slots.get("people"):
        parts.append(f"{slots['people']} 人")
    if slots.get("budget_value") and slots.get("budget_type") == "per_person":
        parts.append(f"人均 {slots['budget_value']} 元")
    elif slots.get("budget_value") and slots.get("budget_type") == "total":
        parts.append(f"总价 {slots['budget_value']} 元")
    if "spicy" in slots.get("exclusions", []):
        parts.append("不吃辣")
    if "seafood" in slots.get("exclusions", []):
        parts.append("不吃海鲜")
    if "kid" in slots.get("preferences", []):
        parts.append("带小孩")
    if "date" in slots.get("preferences", []):
        parts.append("偏约会")
    return "、".join(parts) or "当前条件"


def _no_result(session, trace_id, notes, tools, skipped_conflict: int, map_down: bool) -> dict:
    slots = session.slots
    message = f"没有找到同时满足{_constraint_text(slots)}的已核实门店。硬约束没有放宽。"
    if skipped_conflict:
        message += f"另有 {skipped_conflict} 家门店价格来源冲突，未当作满足预算。"
    suggestions = []
    if slots.get("radius_m"):
        widened = max(int(slots["radius_m"]) + 2000, 5000)
        suggestions.append(f"把范围扩大到 {widened / 1000:g} 公里")
    if slots.get("budget_type") == "per_person" and slots.get("budget_value"):
        suggestions.append(f"把人均预算提高到 {int(slots['budget_value']) + 40}")
    if slots.get("budget_type") == "total" and slots.get("budget_value"):
        suggestions.append(f"把总价提高到 {int(slots['budget_value']) + 80}")
    spicy_themes = {"火锅", "川菜", "湘菜", "烧烤"}
    if slots.get("subcategory") in spicy_themes and "spicy" in slots.get("exclusions", []):
        suggestions = ["看看不辣的餐厅", "可以接受火锅"]
    if not suggestions:
        suggestions = ["三里屯附近，两人吃饭，人均 100，不吃辣"]
    payload = _base(trace_id, "find_store", "no_result", message, session, suggestions=suggestions, notices=notes)
    payload["trace"]["tools"] = tools.events
    payload["trace"]["degraded"] = map_down
    if map_down:
        payload["status"] = "partial"
        payload["message"] += "地图工具也失败了，所以不能用距离放宽条件。"
    return payload


def _attach_route(payload, session, kb, tools, origin, preferred_id, rejected_name) -> None:
    if rejected_name and not preferred_id:
        payload["status"] = "partial"
        payload["message"] += "还不能查路线。你可以指定新列表里的第几家。"
        payload["suggestions"] = ["第一家怎么去", "第二家怎么去", *payload["suggestions"]]
        return
    target_id = preferred_id or (session.candidates[0] if session.candidates else None)
    if target_id is None:
        return
    if not origin:
        payload["status"] = "partial"
        payload["message"] += "还缺出发位置，所以只保留了门店和地址，没有估算时间。"
        return
    store = kb.get_store(target_id)
    if not store:
        return
    try:
        route = tools.route(origin, store)
    except ToolError:
        payload["status"] = "partial"
        payload["message"] += f"路线工具不可用。{store['branch_name']}的地址是{store['address']}。这次不估算耗时。"
        payload["trace"]["degraded"] = True
        payload["trace"]["tools"] = tools.events
        return
    session.selected_store_id = target_id
    route["note"] = "若你指的不是这一家，直接说第几家怎么去。"
    if not preferred_id:
        payload["message"] += f"路线先按当前列表里的「{store['branch_name']}」给出直线距离。"
    payload["route"] = route
    payload["trace"]["tools"] = tools.events


def _answer_followup(session, parsed, kb, tools, trace_id, notes, now) -> dict:
    if parsed.ordinal:
        store_id, error = _ordinal_store(session, parsed.ordinal)
        if error:
            return _ask(session, trace_id, parsed.intent, error, ["比较前两家"] if session.candidates else _examples(), count=False)
        session.selected_store_id = store_id
    elif parsed.named_brand:
        chosen, ambiguous = _resolve_named_stores(kb, _last_user_text(session))
        if ambiguous:
            return _branch_clarify(session, trace_id, ambiguous)
        if len(chosen) == 1:
            session.selected_store_id = chosen[0]["store_id"]
        elif len(chosen) != 1:
            return _ask(session, trace_id, parsed.intent, "要看哪一家？可以说第几家，或加上商圈。", ["第二家有团购吗", "第二家怎么去"], count=False)
    if not session.selected_store_id and session.candidates:
        session.selected_store_id = session.candidates[0]
    if not session.selected_store_id:
        return _ask(session, trace_id, parsed.intent, "还没有确定的门店。可以先说区域、人数和预算。", _examples())
    store = kb.get_store(session.selected_store_id)
    if parsed.intent == "package" or (parsed.intent == "route" and False):
        return _package_payload(session, store, kb, trace_id, notes, now)
    if parsed.intent == "route":
        payload = _base(trace_id, "route", "ok", f"看「{store['branch_name']}」怎么去。", session, notices=notes)
        origin = _origin(kb, session.slots)
        _attach_route(payload, session, kb, tools, origin, store["store_id"], None)
        payload["trace"]["tools"] = tools.events
        return payload
    return _package_payload(session, store, kb, trace_id, notes, now)


def _package_payload(session, store, kb, trace_id, notes, now) -> dict:
    packages = kb.packages_of(store["store_id"])
    today = now.date().isoformat()
    alive = [package for package in packages if _package_alive(package, today)]
    expired = [package for package in packages if package not in alive]
    fitting = [package for package in alive if _package_fits(package, session.slots, now)]
    shown = sorted(fitting, key=lambda item: item["price_fen"])
    lines = [f"「{store['branch_name']}」的团购只展示未过期、且符合当前人数和预算的套餐。"]
    if store["price_conflict"]:
        lines.append("这家门店的人均价格来源冲突，待核实；下面只引用套餐自己的价格证据。")
    if not shown:
        lines.append("没有可推荐的套餐。")
    structured = []
    evidence_ids = []
    for package in shown:
        limits = _package_limits(package)
        structured.append(
            {
                "package_id": package["package_id"],
                "name": package["name"],
                "price_text": f"总价 {yuan(package['price_fen'])} 元",
                "party_text": f"适用 {package['party_min']}–{package['party_max']} 人",
                "limits": limits,
                "valid_until": package["valid_until"],
                "purchase_url": None,
            }
        )
        evidence_ids.extend(package.get("evidence_ids") or [])
        lines.append(f"{package['name']}：总价 {yuan(package['price_fen'])} 元，适用 {package['party_min']}–{package['party_max']} 人。{'；'.join(limits)}。")
    if expired:
        lines.append(f"{len(expired)} 个过期套餐没有推荐。")
    unfit = len(alive) - len(shown)
    if unfit:
        lines.append(f"{unfit} 个未过期套餐不符合当前人数或预算，没有放进推荐。")
    lines.append("购买链接未接入授权渠道。人均和套餐总价是两种口径。")
    if shown:
        session.selected_package_id = shown[0]["package_id"]
    payload = _base(trace_id, "package", "ok" if shown else "no_result", "".join(lines), session, notices=notes, suggestions=["这个店怎么去", "换几家"])
    payload["packages"] = structured
    payload["focus_store"] = {"store_id": store["store_id"], "name": store["branch_name"], "address": store["address"]}
    payload["trace"]["evidence_ids"] = evidence_ids
    if store["store_id"] in session.candidates:
        payload["recommendations"] = []
    return payload


def _answer_compare(session, text, kb, trace_id, notes) -> dict:
    chosen, ambiguous = _resolve_named_stores(kb, text)
    if ambiguous and len(chosen) < 2:
        return _branch_clarify(session, trace_id, ambiguous)
    if len(chosen) < 2 and ( "前两家" in text or "这两家" in text or "前2家" in text):
        if len(session.candidates) < 2:
            return _ask(session, trace_id, "compare", "当前列表不足两家，没法比较。", _examples(), count=False)
        chosen = [kb.get_store(session.candidates[0]), kb.get_store(session.candidates[1])]
    if len(chosen) < 2 and session.candidates and any(word in text for word in ("比较", "对比", "哪个", "哪家")):
        if len(session.candidates) >= 2 and not chosen:
            chosen = [kb.get_store(session.candidates[0]), kb.get_store(session.candidates[1])]
    if len(chosen) < 2:
        return _ask(session, trace_id, "compare", "请指出两家分店，或说「比较前两家」。同名店需要带上商圈。", ["比较前两家"], count=False)
    focus = "带小孩" if ("小孩" in text or "孩子" in text or "kid" in session.slots["preferences"]) else None
    rows = []
    for store in chosen[:2]:
        aspects = store.get("aspects") or {}
        rows.append(
            {
                "store_id": store["store_id"],
                "name": store["branch_name"],
                "kid_friendly": store["kid_friendly"],
                "date_friendly": store["date_friendly"],
                "ratings": store.get("ratings") or [],
                "aspects": aspects,
                "price_text": _price_text(store),
            }
        )
    lines = ["下面按同一维度比较，口味、服务、环境和性价比只归纳已有样本。不同平台的评分没有平均。"]
    for row in rows:
        if not row["ratings"]:
            lines.append(f"{row['name']}没有可归纳的评价样本。")
            continue
        lines.append(f"{row['name']}：")
        for aspect, payload in row["aspects"].items():
            lines.append(
                f"{aspect}（{payload['platform']}，{payload['review_count']} 条，{payload['period']}）：{payload['text']}。"
            )
        for rating in row["ratings"]:
            lines.append(f"评分来源 {rating['platform']} {rating['rating_value']:.1f}/{rating['rating_scale']}，{rating['review_count']} 条。")
    if focus == "带小孩":
        for row in rows:
            if row["kid_friendly"]:
                lines.append(f"{row['name']}有亲子标注，这只说明数据里标了适合带小孩，不是现场保证。")
            else:
                lines.append(f"{row['name']}没有亲子标注，不能判断适合带小孩。")
    payload = _base(trace_id, "compare", "ok", "".join(lines), session, notices=notes, suggestions=["第一家怎么去", "第二家有团购吗"])
    payload["comparison"] = {"stores": rows, "focus": focus, "averaged": False}
    return payload


def _answer_ranking(session, text, kb, tools, trace_id, notes) -> dict:
    theme = None
    for word in ("火锅", "粤菜", "川菜", "日料", "西餐", "北京菜", "江浙菜", "素食", "密室", "剧本杀", "电影", "酒吧", "约会", "KTV"):
        if word in text:
            theme = "粤菜" if word == "约会" else ("电影院" if word == "电影" else word)
            break
    city = session.slots.get("city") or (PILOT_CITY if "北京" in text or session.slots.get("location") else None)
    area = session.slots.get("location")
    if area is None:
        landmark = kb.landmark(text)
        if landmark and not landmark["ambiguous"]:
            area = landmark["area"]["name"]
            city = PILOT_CITY
    try:
        found = tools.search_rankings(city, None, theme, area)
    except ToolError as exc:
        payload = _base(
            trace_id,
            "ranking",
            "partial",
            f"搜索没有完成（{exc.code}）。这次不展示榜单。",
            session,
            notices=notes,
        )
        payload["trace"]["tools"] = tools.events
        payload["trace"]["degraded"] = True
        payload["trace"]["error_code"] = exc.code
        return payload
    rows = []
    seen = set()
    for ranking in found["rankings"]:
        published = ranking["published_at"] or "时效未知"
        item = {
            "ranking_id": ranking["ranking_id"],
            "title": ranking["title"],
            "published_at": ranking["published_at"],
            "captured_at": ranking["captured_at"],
            "freshness_label": published if ranking["published_at"] else "时效未知",
            "source_name": ranking["source_name"],
            "source_type": "DEMO",
            "stores": [],
        }
        for store_id in ranking["store_ids"]:
            if store_id in seen:
                continue
            store = kb.get_store(store_id)
            if not store or store["status"] != "on":
                continue
            seen.add(store_id)
            item["stores"].append({"store_id": store_id, "name": store["branch_name"], "business_area": store["business_area"]})
        rows.append(item)
    if not rows:
        message = "没有找到带有来源的已维护榜单，我不会编造排名。"
        status = "no_result"
    else:
        message = "下面是已维护榜单。没有发布日期的条目标为时效未知；抓取时间不等于发布日期。"
        status = "ok"
        for item in rows:
            when = item["freshness_label"]
            message += f"{item['title']}，来源 {item['source_name']}，发布日期 {when}，抓取时间 {item['captured_at']}。"
    payload = _base(trace_id, "ranking", status, message, session, notices=notes)
    payload["rankings"] = rows
    payload["trace"]["tools"] = tools.events
    payload["trace"]["evidence_ids"] = [ranking["evidence_id"] for ranking in found["rankings"] if ranking.get("evidence_id")]
    return payload


def _answer_faq(session, text, kb, trace_id, notes) -> dict:
    compact = text.replace(" ", "")
    best = None
    best_len = -1
    for faq in kb.faqs:
        for candidate in [faq["question"], *faq["aliases"]]:
            normalized = candidate.replace(" ", "")
            if normalized and (normalized in compact or compact in normalized) and len(normalized) > best_len:
                best = faq
                best_len = len(normalized)
    if best is None:
        payload = _base(trace_id, "faq", "no_result", "知识库里没有对应规则。我不会把某一家的条款说成全平台承诺，请到购买页或商家处核实。", session, notices=notes)
        return payload
    message = best["answer"] + f"适用范围：{best['scope']}。版本 {best['version']}。"
    if "预约" in compact:
        chosen, ambiguous = _resolve_named_stores(kb, text)
        if ambiguous and not chosen:
            return _branch_clarify(session, trace_id, ambiguous)
        if len(chosen) == 1:
            store = chosen[0]
            packages = [package for package in kb.packages_of(store["store_id"]) if package["status"] == "on"]
            if packages:
                required = [package["name"] for package in packages if package["reservation_required"]]
                if required:
                    message = f"「{store['branch_name']}」当前这些未下架套餐写明需要预约：{'、'.join(required)}。这不能推广成其他门店或全平台规则。"
                else:
                    message = f"「{store['branch_name']}」当前套餐条款没有写必须预约。没写不等于所有日期都能直接去，仍以购买页为准。"
    payload = _base(trace_id, "faq", "ok", message, session, notices=notes)
    payload["faq"] = {"faq_id": best["faq_id"], "question": best["question"], "scope": best["scope"], "evidence_id": best["evidence_id"]}
    payload["trace"]["evidence_ids"] = [best["evidence_id"]]
    return payload


def _resolve_named_stores(kb: KnowledgeBase, text: str) -> tuple[list[dict], list]:
    exact = [store for store in kb.on_stores() if store["branch_name"] in text]
    if len(exact) >= 2:
        return exact[:2], []
    brands = []
    for brand in sorted({store["brand"] for store in kb.on_stores()}, key=len, reverse=True):
        if brand and brand in text and not any(brand in chosen and brand != chosen for chosen in brands):
            brands.append(brand)
    chosen = list(exact)
    ambiguous = []
    for brand in brands:
        if any(store["brand"] == brand for store in chosen):
            continue
        rows = [store for store in kb.on_stores() if store["brand"] == brand]
        area_hits = [store for store in rows if store["business_area"] in text]
        use = area_hits or rows
        if len(use) == 1:
            chosen.append(use[0])
        elif len(use) > 1:
            ambiguous.append((brand, use))
    return chosen, ambiguous


def _branch_clarify(session, trace_id, ambiguous) -> dict:
    brand, rows = ambiguous[0]
    names = [store["branch_name"] for store in rows[:4]]
    return _ask(session, trace_id, "clarify", f"「{brand}」有多家分店，请指定一家：" + "、".join(names) + "。", names[:3], count=False)


def _ordinal_store(session: Session, ordinal: int) -> tuple[str | None, str | None]:
    if not session.candidates:
        return None, "上一轮没有门店列表，我不能把「第几家」套到别的结果上。"
    if ordinal < 1 or ordinal > len(session.candidates):
        return None, f"当前列表只有 {len(session.candidates)} 家，没有第 {ordinal} 家。"
    return session.candidates[ordinal - 1], None


def _origin(kb: KnowledgeBase, slots: dict) -> dict | None:
    if not slots.get("location"):
        return None
    for area in kb.areas:
        if area["name"] == slots["location"]:
            return {"name": area["name"], "lng": area["lng"], "lat": area["lat"], "coord_system": "GCJ-02"}
    return None


def _last_user_text(session: Session) -> str:
    for item in reversed(session.history):
        if item["role"] == "user":
            return item["text"]
    return ""


def _is_stale(value: str | None, now: datetime) -> bool:
    if not value:
        return True
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=now.tzinfo)
    return now - moment > timedelta(hours=24)


def _examples_for_area(slots: dict) -> list[str]:
    return _missing_suggestions(slots)


def _ask(session, trace_id, intent, message, suggestions, count: bool = True) -> dict:
    if count and session.clarify_streak >= 2:
        if session.slots.get("budget_value") and not session.slots.get("budget_type"):
            message = "我不再猜测预算口径。请直接选择：这是总价，或这是人均。"
            suggestions = ["是总价", "是人均"]
        else:
            message = "我先不继续追问，也不会替你假设预算。可以直接选：三里屯 3 公里内的餐饮，或国贸 3 公里内的餐饮。"
            suggestions = ["三里屯附近 3 公里，吃饭", "国贸附近 3 公里，吃饭"]
    elif count:
        session.clarify_streak += 1
    else:
        session.clarify_streak = 0
    payload = _base(trace_id, intent, "clarify", message, session, suggestions=suggestions)
    return _finish(payload, get_kb())


def _base(trace_id, intent, status, message, session, recommendations=None, suggestions=None, notices=None) -> dict:
    notice_list = [DEMO_NOTICE]
    for note in notices or []:
        if note and note not in notice_list:
            notice_list.append(note)
    return {
        "status": status,
        "trace_id": trace_id,
        "intent": intent,
        "message": message,
        "recommendations": recommendations or [],
        "comparison": None,
        "route": None,
        "faq": None,
        "rankings": [],
        "packages": [],
        "suggestions": suggestions or [],
        "slots": slots_public(session.slots),
        "notices": notice_list,
        "list_version": session.list_version,
        "selected_store_id": session.selected_store_id,
        "trace": {"intent": intent, "tools": [], "evidence_ids": [], "degraded": False, "error_code": None},
    }


def _emit(payload: dict, session: Session, kb: KnowledgeBase) -> dict:
    if payload.get("status") != "clarify":
        session.clarify_streak = 0
    return _finish(payload, kb)


def _finish(payload: dict, kb: KnowledgeBase) -> dict:
    allowed = {store["store_id"] for store in kb.on_stores()}
    return validate_and_repair(payload, allowed)


def blank_session(session_id: str = "demo", user_id: str = "demo-user") -> Session:
    session = Session(session_id=session_id, user_id=user_id)
    session.slots = empty_slots()
    return session
