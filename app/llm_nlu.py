"""规则没有把握时，才把原句交给大模型补意图和槽位。

金额、人数和门店是否存在仍由代码核对。没有 API key 时保持规则结果。
"""

from __future__ import annotations

import json
import os
import re
import urllib.request

from app.catalog import AREAS, KnowledgeBase
from app.nlu import ParseResult, cn_to_int, find_store_mentions, parse_message

ALLOWED_INTENTS = {
    "find_store",
    "package",
    "route",
    "compare",
    "faq",
    "ranking",
    "feedback",
    "more",
    "greeting",
    "unknown",
}
_AREA_ALIAS = {}
for _area in AREAS:
    _AREA_ALIAS[_area["name"]] = _area["name"]
    for _alias in _area["aliases"]:
        _AREA_ALIAS[_alias] = _area["name"]

_SYSTEM = """你是本地生活助手的意图补位。规则解析没有把握，只根据用户原句补一个 JSON 对象，不要解释。
可填字段：
intent：find_store、package、route、compare、faq、ranking、feedback、more、greeting、unknown
updates：city、location、category（dining 或 entertainment）、subcategory、people、budget_value、budget_type（per_person 或 total）、radius_m、wants_nearby、exclusions_add（spicy 或 seafood）、preferences_add（kid 或 date）
看不出预算是人均还是总价时，不要填 budget_type。
不要发明用户没说过的商圈、人数、金额或忌口。不要输出门店 id，也不要因为提到店名就把意图改成团购或路线。
"""


class OpenAICompatibleClient:
    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 8.0):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    def complete(self, system: str, user: str) -> str:
        body = json.dumps(
            {
                "model": self.model,
                "temperature": 0,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=body,
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return payload["choices"][0]["message"]["content"]


def env_client() -> OpenAICompatibleClient | None:
    api_key = os.environ.get("LLM_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if not api_key:
        return None
    return OpenAICompatibleClient(
        base_url=os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1"),
        api_key=api_key,
        model=os.environ.get("LLM_MODEL", "gpt-4o-mini"),
        timeout=float(os.environ.get("LLM_TIMEOUT", "8")),
    )


def parse_with_fallback(text: str, slots: dict, kb: KnowledgeBase, has_list: bool, client=None) -> ParseResult:
    parsed = parse_message(text, slots, kb, has_list)
    parsed.nlu_source = "rules"
    parsed.llm_called = False
    if not needs_llm_fallback(parsed, text):
        return parsed
    if client is None:
        client = env_client()
    if not client:
        return parsed
    parsed.llm_called = True
    try:
        raw = client.complete(_SYSTEM, text.strip())
        data = _extract_json(raw)
    except Exception:
        return parsed
    merged = _apply_llm(parsed, data, text, kb)
    merged.llm_called = True
    return merged


def needs_llm_fallback(result: ParseResult, text: str) -> bool:
    if result.intent in {"reset", "delete_preference", "greeting", "faq", "save_preference", "ranking", "compare", "package", "route", "more", "feedback"}:
        return False
    if result.intent == "unknown":
        return True
    compact = text.replace(" ", "")
    exclusions = result.updates.get("exclusions_add") or []
    missed_money = "budget_value" not in result.updates and bool(re.search(r"块|花销|花费|百十", compact))
    missed_spice = "辣" in compact and "spicy" not in exclusions
    missed_seafood = "海鲜" in compact and "seafood" not in exclusions
    missed_people = "people" not in result.updates and bool(re.search(r"俩|两口|口子|口人", compact))
    return result.intent in {"find_store", "clarify"} and (missed_money or missed_spice or missed_seafood or missed_people)


def _apply_llm(parsed: ParseResult, data: dict, text: str, kb: KnowledgeBase) -> ParseResult:
    if not isinstance(data, dict):
        return parsed
    intent = data.get("intent")
    if intent not in ALLOWED_INTENTS or intent == "unknown":
        return parsed
    compact = text.replace(" ", "")
    if intent == "package" and not re.search(r"团购|套餐|券", compact):
        intent = "find_store"
    if intent == "route" and not re.search(r"怎么去|怎么走|路线|导航", compact):
        intent = "find_store"
    if intent == "compare" and not re.search(r"比较|对比|哪个|哪家", compact):
        intent = "find_store"
    if intent == "ranking" and not re.search(r"榜|最火|出圈|排行", compact):
        intent = "find_store"
    updates = _validated_updates(data.get("updates") or {}, compact)
    if intent == "find_store" and not updates and parsed.intent != "unknown":
        return parsed
    result = ParseResult(intent=intent, updates=updates, nlu_source="llm_fallback", llm_called=True)
    if intent == "find_store" and re.search(r"怎么去|怎么走|路线|导航", compact):
        result.secondary_intent = "route"
    mentions = find_store_mentions(kb, compact)
    if intent in {"package", "route"}:
        result.store_mentions = mentions
        result.named_brand = bool(mentions)
    return result


def _validated_updates(raw: dict, compact: str) -> dict:
    if not isinstance(raw, dict):
        return {}
    updates = {}
    location = raw.get("location")
    if isinstance(location, str):
        for alias, canonical in _AREA_ALIAS.items():
            if alias in compact and location in {alias, canonical}:
                updates["location"] = canonical
                updates["city"] = "北京"
                break
    city = raw.get("city")
    if city == "北京" and "北京" in compact:
        updates["city"] = "北京"
    elif city in {"上海", "广州", "深圳", "杭州", "成都"} and city in compact:
        updates["city"] = city
    category = raw.get("category")
    if category == "dining" and re.search(r"吃|饭|餐|菜|火锅|搓|馆", compact):
        updates["category"] = "dining"
    elif category == "entertainment" and re.search(r"玩|密室|剧本|电影|酒吧|唱歌", compact):
        updates["category"] = "entertainment"
    subcategory = raw.get("subcategory")
    if isinstance(subcategory, str) and subcategory and subcategory.lower() in compact.lower():
        updates["subcategory"] = subcategory
        if subcategory in {"密室", "剧本杀", "电影院", "KTV", "酒吧", "桌游", "SPA"}:
            updates["category"] = "entertainment"
        else:
            updates["category"] = updates.get("category", "dining")
    people = raw.get("people")
    if isinstance(people, int) and _people_attested(people, compact):
        updates["people"] = people
    budget = raw.get("budget_value")
    if isinstance(budget, int) and _number_attested(budget, compact):
        updates["budget_value"] = budget
        budget_type = raw.get("budget_type")
        if budget_type in {"per_person", "total"}:
            updates["budget_type"] = budget_type
    radius = raw.get("radius_m")
    if isinstance(radius, int) and 300 <= radius <= 20000 and re.search(r"米|公里|千米", compact):
        updates["radius_m"] = radius
    if raw.get("wants_nearby") is True and re.search(r"附近|周围|周边|旁边|那边", compact):
        updates["wants_nearby"] = True
    exclusions = []
    for item in raw.get("exclusions_add") or []:
        if item == "spicy" and "辣" in compact:
            exclusions.append("spicy")
        elif item == "seafood" and "海鲜" in compact:
            exclusions.append("seafood")
    if exclusions:
        updates["exclusions_add"] = exclusions
    preferences = []
    for item in raw.get("preferences_add") or []:
        if item == "kid" and re.search(r"小孩|孩子|娃", compact):
            preferences.append("kid")
        elif item == "date" and re.search(r"约会|情侣", compact):
            preferences.append("date")
    if preferences:
        updates["preferences_add"] = preferences
    return updates


def _people_attested(value: int, compact: str) -> bool:
    if not 1 <= value <= 20:
        return False
    if str(value) in compact:
        return True
    if value == 2 and any(token in compact for token in ("俩", "两口", "两人", "两个人")):
        return True
    digits = "零一二三四五六七八九"
    if value < len(digits):
        word = digits[value]
        if f"{word}人" in compact or f"{word}口" in compact or f"{word}个" in compact:
            return True
    return False


def _number_attested(value: int, compact: str) -> bool:
    if str(value) in compact:
        return True
    width = min(4, len(compact))
    for size in range(1, width + 1):
        for index in range(0, len(compact) - size + 1):
            if cn_to_int(compact[index : index + size]) == value:
                return True
    return False


def _extract_json(raw: str) -> dict:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?", "", text).strip()
        text = re.sub(r"```$", "", text).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no json")
    data = json.loads(text[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("json is not an object")
    return data
