import json
from collections import Counter
from datetime import datetime
from pathlib import Path

from app.catalog import get_kb
from app.engine import handle_turn
from app.llm_nlu import parse_with_fallback
from app.nlu import parse_message
from app.session import CST, MemoryStore, Session, empty_slots

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=CST)
CORPUS = json.loads((Path(__file__).parent / "fixtures" / "e2e_corpus.json").read_text(encoding="utf-8"))
REQUIRED = ("paraphrase", "negation", "typo_colloquial", "long_question", "multi_intent")


class Spy:
    def __init__(self, payload=None):
        self.calls = 0
        self.payload = payload

    def complete(self, system, user):
        self.calls += 1
        if self.payload is None:
            raise AssertionError(user)
        return json.dumps(self.payload, ensure_ascii=False)


def _run(case, client):
    session = Session(session_id=case["id"], user_id=case["id"])
    memory = MemoryStore()
    previous = []
    for text in case.get("setup") or []:
        first = handle_turn(session, text, memory=memory, now=NOW, llm_client=False)
        previous = [item["store_id"] for item in first["recommendations"]]
    payload = handle_turn(session, case["utterance"], memory=memory, now=NOW, llm_client=client)
    return payload, previous


def _assert_expect(case_id, payload, previous, expect):
    if "status" in expect:
        assert payload["status"] in expect["status"], case_id
    if "intent" in expect:
        assert payload["intent"] == expect["intent"], (case_id, payload["intent"], payload["message"])
    if "llm_fallback" in expect:
        assert payload["trace"]["llm_fallback"] is expect["llm_fallback"], case_id
    slots = payload["slots"]
    for key, value in (expect.get("slots") or {}).items():
        if key == "exclusions":
            assert slots["exclusions"] == value, (case_id, slots["exclusions"])
        else:
            assert slots.get(key) == value, (case_id, key, slots.get(key))
    if "min_recommendations" in expect:
        assert len(payload["recommendations"]) >= expect["min_recommendations"], case_id
    if expect.get("route"):
        assert payload["route"] is not None, case_id
        assert payload["route"]["duration_s"] is None
    if expect.get("rankings"):
        assert payload["rankings"], case_id
    if expect.get("faq"):
        assert payload["faq"], case_id
    for snippet in expect.get("message_contains") or []:
        assert snippet in payload["message"], case_id
    if expect.get("exclude_previous") and payload["recommendations"]:
        assert set(previous).isdisjoint({item["store_id"] for item in payload["recommendations"]}), case_id


def test_corpus_covers_five_phenomena():
    counts = Counter(case["category"] for case in CORPUS["cases"])
    for name in REQUIRED:
        assert counts[name] >= 4


def test_rule_cases_do_not_call_llm_and_match_gold():
    for case in CORPUS["cases"]:
        if case["mode"] != "rules":
            continue
        spy = Spy()
        payload, previous = _run(case, spy)
        assert spy.calls == 0, case["id"]
        _assert_expect(case["id"], payload, previous, case["expect"])


def test_llm_cases_need_fallback_and_then_match_gold():
    for case in CORPUS["cases"]:
        if case["mode"] != "needs_llm":
            continue
        before, previous = _run(case, False)
        assert before["trace"]["llm_fallback"] is False
        _assert_expect(case["id"] + ":before", before, previous, case["without_llm"])
        spy = Spy(case["llm"])
        payload, previous = _run(case, spy)
        assert spy.calls == 1, case["id"]
        _assert_expect(case["id"], payload, previous, case["expect"])


def test_store_name_is_an_independent_span_only_for_package_or_route():
    kb = get_kb()
    slots = empty_slots()
    compared = parse_message("比较岭南小馆和京味家常", slots, kb, False)
    assert compared.intent == "compare"
    assert compared.named_brand is False
    assert compared.store_mentions == []
    glued = parse_message("三里屯附近两人吃饭人均100，想吃岭南小馆那种", slots, kb, False)
    assert glued.intent == "find_store"
    assert glued.named_brand is False
    packaged = parse_message("岭南小馆有团购吗", slots, kb, False)
    assert packaged.intent == "package"
    assert packaged.named_brand is True
    assert packaged.store_mentions[0]["text"] == "岭南小馆"
    routed = parse_message("去岭南小馆怎么走", slots, kb, False)
    assert routed.intent == "route"
    assert routed.named_brand is True


def test_llm_cannot_invent_budget_or_force_package_from_a_store_name():
    kb = get_kb()

    class Fake:
        def complete(self, system, user):
            return json.dumps(
                {
                    "intent": "package",
                    "updates": {"location": "三里屯", "budget_value": 999, "budget_type": "per_person", "people": 2},
                },
                ensure_ascii=False,
            )

    parsed = parse_with_fallback("三里屯那边儿，俩口子想搓一顿吃的", empty_slots(), kb, False, client=Fake())
    assert parsed.llm_called is True
    assert parsed.intent == "find_store"
    assert parsed.named_brand is False
    assert "budget_value" not in parsed.updates
    assert parsed.updates["location"] == "三里屯"
    assert parsed.updates["people"] == 2
