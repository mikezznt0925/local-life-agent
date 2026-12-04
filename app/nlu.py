"""规则型意图识别与槽位提取。金额口径不明时追问，不沿用旧口径。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.catalog import KnowledgeBase

CN_DIGIT = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}

CITY_WORDS = {
    "北京": "北京",
    "北京市": "北京",
    "上海": "上海",
    "上海市": "上海",
    "广州": "广州",
    "深圳": "深圳",
    "杭州": "杭州",
    "成都": "成都",
}

SUBCATEGORY_WORDS = [
    ("火锅", "dining", "火锅"),
    ("川菜", "dining", "川菜"),
    ("粤菜", "dining", "粤菜"),
    ("日料", "dining", "日料"),
    ("西餐", "dining", "西餐"),
    ("北京菜", "dining", "北京菜"),
    ("江浙菜", "dining", "江浙菜"),
    ("本帮菜", "dining", "江浙菜"),
    ("素食", "dining", "素食"),
    ("湘菜", "dining", "湘菜"),
    ("烧烤", "dining", "烧烤"),
    ("密室", "entertainment", "密室"),
    ("剧本杀", "entertainment", "剧本杀"),
    ("电影", "entertainment", "电影院"),
    ("KTV", "entertainment", "KTV"),
    ("ktv", "entertainment", "KTV"),
    ("酒吧", "entertainment", "酒吧"),
    ("桌游", "entertainment", "桌游"),
    ("SPA", "entertainment", "SPA"),
    ("按摩", "entertainment", "SPA"),
]


@dataclass
class ParseResult:
    intent: str = "unknown"
    secondary_intent: str | None = None
    ordinal: int | None = None
    ordinal_pair: bool = False
    clear_session: bool = False
    clear_budget: bool = False
    clear_exclusions: bool = False
    delete_long_term: bool = False
    save_long_term: bool = False
    relative_cheaper: bool = False
    exclude_shown: bool = False
    remove_exclusions: list[str] = field(default_factory=list)
    clear_subcategory: bool = False
    clear_shown: bool = False
    named_brand: bool = False
    store_mentions: list = field(default_factory=list)
    updates: dict = field(default_factory=dict)
    faq_query: bool = False
    nlu_source: str = "rules"
    llm_called: bool = False


def cn_to_int(text: str) -> int | None:
    text = text.strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if text == "十":
        return 10
    if text == "一百":
        return 100
    if text.startswith("一百"):
        rest = cn_to_int(text[2:]) or 0
        return 100 + rest
    if "百" in text:
        left, right = text.split("百", 1)
        hundreds = CN_DIGIT.get(left, 1 if left == "" else None)
        if hundreds is None:
            return None
        return hundreds * 100 + (cn_to_int(right) or 0)
    if text.startswith("十"):
        return 10 + CN_DIGIT.get(text[1:], 0)
    if "十" in text:
        left, right = text.split("十", 1)
        tens = CN_DIGIT.get(left)
        if tens is None:
            return None
        return tens * 10 + (CN_DIGIT.get(right, 0) if right else 0)
    if text in CN_DIGIT:
        return CN_DIGIT[text]
    return None


def _number_token(token: str) -> int | None:
    return cn_to_int(token)


def parse_message(text: str, slots: dict, kb: KnowledgeBase, has_list: bool) -> ParseResult:
    raw = text.strip()
    result = ParseResult()
    if not raw:
        result.intent = "clarify"
        return result

    if re.search(r"清空会话|重新开始|清除会话|忘掉这次|重置对话", raw):
        result.clear_session = True
        result.intent = "reset"
        return result
    if re.search(r"删除偏好|忘掉偏好|不要保存偏好|清除偏好", raw):
        result.delete_long_term = True
        result.intent = "delete_preference"
        return result

    compact = raw.replace(" ", "")
    if re.search(r"可以接受辣|能吃辣|辣也可以|接受火锅", compact):
        result.remove_exclusions.append("spicy")
    if re.search(r"看看不辣的餐厅|只看不辣", compact):
        result.clear_subcategory = True
        result.updates["category"] = "dining"
        if "spicy" not in (slots.get("exclusions") or []):
            result.updates["exclusions_add"] = ["spicy"]

    if re.search(r"不要限制预算|预算不限|不限预算|取消预算", compact):
        result.clear_budget = True
    if re.search(r"不忌口|什么都能吃|取消忌口", compact):
        result.clear_exclusions = True
    if re.search(r"记住|同意保存|长期记住|可以长期记", compact):
        result.save_long_term = True
    if re.search(r"便宜一点|更便宜|再便宜|便宜些|再低一点", compact) and not re.search(r"人均|总价", compact):
        result.relative_cheaper = True
    if re.search(r"换一家|换几家|再来几家|不要这几家|换一批|不看这几家", compact):
        result.exclude_shown = True
    if re.search(r"重新看全部|取消排除|刚才那些也可以", compact):
        result.clear_shown = True

    for word, city in CITY_WORDS.items():
        if word in compact:
            result.updates["city"] = city
            break

    landmark = kb.landmark(compact)
    if landmark and not landmark["ambiguous"]:
        result.updates["location"] = landmark["area"]["name"]
        result.updates["city"] = landmark["area"].get("city", "北京") if "city" in landmark["area"] else "北京"
    elif landmark and landmark["ambiguous"]:
        result.updates["location_ambiguous"] = [item["name"] for item in landmark["options"]]

    if re.search(r"附近|周围|周边", compact):
        result.updates["wants_nearby"] = True

    radius = re.search(r"(\d+(?:\.\d+)?)\s*(公里|千米|km|KM|米)", raw, re.I)
    if radius:
        value = float(radius.group(1))
        unit = radius.group(2).lower()
        meters = int(value * 1000) if unit in {"公里", "千米", "km"} else int(value)
        result.updates["radius_m"] = meters
        result.updates["wants_nearby"] = True

    people = re.search(r"([0-9]{1,2}|[一两二三四五六七八九十]{1,3})\s*(?:个|位)?(?:人|位)(?!家)", compact)
    if people:
        result.updates["people"] = _number_token(people.group(1))

    if re.search(r"周末|周六|周日|节假日", compact):
        result.updates["visit_time"] = "weekend"
    elif re.search(r"工作日|周中", compact):
        result.updates["visit_time"] = "weekday"

    for word, category, subcategory in SUBCATEGORY_WORDS:
        if word.lower() in compact.lower() or word in compact:
            result.updates["category"] = category
            result.updates["subcategory"] = subcategory
            break
    if "category" not in result.updates:
        if re.search(r"吃饭|餐厅|餐馆|馆子|餐饮|菜馆|找店吃饭|聚餐", compact):
            result.updates["category"] = "dining"
        elif re.search(r"休闲|娱乐|约会店|玩的地方", compact):
            result.updates["category"] = "entertainment"

    if re.search(r"不吃辣|不要辣|忌辣|不能吃辣|别放辣|清淡|太辣", compact):
        result.updates.setdefault("exclusions_add", []).append("spicy")
    if re.search(r"海鲜过敏|不吃海鲜|对海鲜过敏", compact):
        result.updates.setdefault("exclusions_add", []).append("seafood")
    if re.search(r"带小孩|亲子|适合孩子|带孩子|带娃", compact):
        result.updates.setdefault("preferences_add", []).append("kid")
    if re.search(r"约会|情侣|二人世界", compact):
        result.updates.setdefault("preferences_add", []).append("date")

    per = re.search(
        r"人均(?:预算)?(?:大约|大概|约|左右|不超过|不超|少于|小于|提高到|调到|到)?\s*([0-9]{1,4}|[一二三四五六七八九十百]{1,6})",
        compact,
    )
    total = re.search(
        r"(?:总价|一共|总共|合计)(?:预算)?(?:大约|大概|不超过|不超|以内|内|少于|提高到|到)?\s*([0-9]{1,5}|[一二三四五六七八九十百]{1,7})",
        compact,
    )
    total_tail = re.search(r"([0-9]{2,5})\s*元?(?:的)?总价", compact)
    if per:
        result.updates["budget_value"] = _number_token(per.group(1))
        result.updates["budget_type"] = "per_person"
    elif total:
        result.updates["budget_value"] = _number_token(total.group(1))
        result.updates["budget_type"] = "total"
    elif total_tail:
        result.updates["budget_value"] = int(total_tail.group(1))
        result.updates["budget_type"] = "total"
    else:
        ambiguous = re.search(r"(?:预算)\s*([0-9]{2,5})", compact) or re.search(r"([0-9]{2,5})\s*元?\s*(?:以内|以下|内)(?!的?总价)", compact)
        if ambiguous and not result.clear_budget:
            result.updates["budget_value"] = int(ambiguous.group(1))
            result.updates["budget_type"] = None
            result.updates["budget_ambiguous"] = True

    if re.search(r"是总价|按总价", compact) and "人均" not in compact:
        result.updates["budget_type"] = "total"
        result.updates["budget_confirm"] = "total"
    elif re.search(r"是人均|按人均", compact) and "总价" not in compact:
        result.updates["budget_type"] = "per_person"
        result.updates["budget_confirm"] = "per_person"

    ordinal = re.search(r"第\s*([123一二两三])\s*家", compact)
    if ordinal:
        result.ordinal = {"1": 1, "2": 2, "3": 3, "一": 1, "二": 2, "两": 2, "三": 3}[ordinal.group(1)]
    if re.search(r"前两家|这两家|前2家", compact):
        result.ordinal_pair = True
    if re.search(r"这家", compact) and result.ordinal is None:
        result.ordinal = 1

    wants_route = bool(re.search(r"怎么去|怎么走|路线|导航|如何到达|怎样到", compact))
    wants_compare = bool(re.search(r"比较|对比|哪个更|哪家更|哪个适合|哪家适合", compact))
    wants_package = bool(re.search(r"团购|套餐|有什么券", compact))
    wants_rank = bool(re.search(r"榜单|排行榜|热门榜|什么最火|热门餐厅|热门火锅", compact))
    feedback = bool(re.search(r"不合适|不太行|不喜欢这家|太贵了|不符合", compact))
    mentions = find_store_mentions(kb, compact)
    result.store_mentions = mentions

    faq_hit = match_faq(compact, kb) is not None
    strong = any(
        [
            "location" in result.updates,
            "people" in result.updates,
            "budget_value" in result.updates,
            "budget_confirm" in result.updates,
            result.exclude_shown,
            result.relative_cheaper,
            result.ordinal is not None,
            wants_compare and (result.ordinal_pair or result.ordinal is not None),
            wants_package and (result.ordinal is not None or bool(mentions) or "people" in result.updates or "budget_value" in result.updates),
            wants_rank and ("location" in result.updates or "category" in result.updates),
        ]
    )
    if faq_hit and not strong:
        result.intent = "faq"
        result.faq_query = True
        result.named_brand = False
        result.store_mentions = []
        return result

    if result.save_long_term and not strong:
        result.intent = "save_preference"
        return result
    if wants_rank:
        result.intent = "ranking"
    elif result.ordinal_pair or wants_compare:
        result.intent = "compare"
    elif result.ordinal and wants_package:
        result.intent = "package"
    elif result.ordinal and wants_route:
        result.intent = "route"
    elif wants_package and (result.ordinal or mentions or "people" in result.updates or "budget_value" in result.updates):
        result.intent = "package"
    elif wants_route and strong:
        result.intent = "find_store"
        result.secondary_intent = "route"
    elif wants_route:
        result.intent = "route"
    elif result.exclude_shown:
        result.intent = "more"
    elif feedback and not any(k in result.updates for k in ("location", "budget_value", "people", "category")):
        result.intent = "feedback"
    elif result.relative_cheaper or any(k in result.updates for k in ("location", "budget_value", "people", "category", "city")):
        result.intent = "find_store"
    elif result.clear_budget or result.remove_exclusions or result.clear_subcategory:
        result.intent = "find_store"
    elif re.search(r"你好|您好|在吗|hello", compact, re.I):
        result.intent = "greeting"
    else:
        result.intent = "faq" if faq_hit else "unknown"
    if wants_route and result.intent not in {"route", "greeting", "faq"}:
        result.secondary_intent = "route"
    result.named_brand = result.intent in {"package", "route"} and bool(mentions)
    if result.intent not in {"package", "route"}:
        result.store_mentions = []
    return result


FAQ_LENGTH_SLACK = 80

_LEFT_BOUNDARY = set("，。！？、；：,.!?;:（）()【】[]\"'“”‘’的和与或及了呢吧啊呀嘛吗在到去从把被给跟同有看问找约 ")
_RIGHT_CUES = ("怎么", "如何", "怎样", "有团", "有套", "有什么券", "的团", "的套", "吗", "呢", "吧", "啊", "呀")


def find_store_mentions(kb: KnowledgeBase, text: str) -> list[dict]:
    """门店名必须自成一块，前后要有标点或虚词，不能从别的词里切出来。"""
    catalog: list[tuple[str, str, str | None, str]] = []
    seen: set[str] = set()
    for store in kb.on_stores():
        branch = store["branch_name"]
        if branch and branch not in seen:
            catalog.append((branch, "branch", store["store_id"], store["brand"]))
            seen.add(branch)
        brand = store["brand"]
        if brand and brand not in seen:
            catalog.append((brand, "brand", None, brand))
            seen.add(brand)
    catalog.sort(key=lambda item: len(item[0]), reverse=True)
    occupied = [False] * len(text)
    found = []
    for name, kind, store_id, brand in catalog:
        start = 0
        while True:
            index = text.find(name, start)
            if index < 0:
                break
            end = index + len(name)
            start = index + 1
            if any(occupied[index:end]):
                continue
            if not _span_is_independent(text, index, end):
                continue
            for cursor in range(index, end):
                occupied[cursor] = True
            found.append(
                {
                    "text": name,
                    "start": index,
                    "end": end,
                    "kind": kind,
                    "brand": brand,
                    "store_id": store_id,
                }
            )
    found.sort(key=lambda item: item["start"])
    return found


def _span_is_independent(text: str, start: int, end: int) -> bool:
    if start > 0 and text[start - 1] not in _LEFT_BOUNDARY:
        return False
    if end >= len(text):
        return True
    rest = text[end:]
    if rest[0] in _LEFT_BOUNDARY:
        return True
    return any(rest.startswith(cue) for cue in _RIGHT_CUES)


def match_faq(compact: str, kb: KnowledgeBase) -> dict | None:
    best = None
    best_len = -1
    for faq in kb.faqs:
        for candidate in [faq["question"], *faq["aliases"]]:
            normalized = candidate.replace(" ", "")
            if not normalized:
                continue
            if normalized in compact or compact in normalized:
                if abs(len(compact) - len(normalized)) <= FAQ_LENGTH_SLACK and len(normalized) > best_len:
                    best = faq
                    best_len = len(normalized)
    return best
