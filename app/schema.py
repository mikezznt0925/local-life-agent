"""结果 Schema 校验。格式最多修复一次，修复时不新增事实。"""

from __future__ import annotations

import copy
import uuid
from typing import Any

STATUSES = {"ok", "clarify", "no_result", "partial", "error"}
REQUIRED = ("status", "trace_id", "intent", "message")


def new_trace_id() -> str:
    return uuid.uuid4().hex[:16]


def schema_errors(payload: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["payload 不是对象"]
    for key in REQUIRED:
        if key not in payload:
            errors.append(f"缺少 {key}")
    status = payload.get("status")
    if status is not None and status not in STATUSES:
        errors.append("status 非法")
    recs = payload.get("recommendations")
    if recs is not None:
        if not isinstance(recs, list):
            errors.append("recommendations 不是数组")
        elif len(recs) > 3:
            errors.append("推荐超过 3 家")
        else:
            for i, rec in enumerate(recs):
                if not isinstance(rec, dict):
                    errors.append(f"recommendations[{i}] 不是对象")
                    continue
                if not rec.get("store_id") or not rec.get("name"):
                    errors.append(f"recommendations[{i}] 缺少门店标识")
    return errors


def _known_ids(allowed_store_ids: set[str] | None) -> set[str] | None:
    return allowed_store_ids


def repair_once(payload: dict[str, Any], allowed_store_ids: set[str] | None = None) -> dict[str, Any]:
    """只补格式、丢弃无法核验的门店，不补价格、评分或新店。"""
    data = copy.deepcopy(payload) if isinstance(payload, dict) else {}
    if data.get("status") not in STATUSES:
        data["status"] = "error"
    if not isinstance(data.get("trace_id"), str) or not data.get("trace_id"):
        data["trace_id"] = new_trace_id()
    if not isinstance(data.get("intent"), str) or not data.get("intent"):
        data["intent"] = "unknown"
    if not isinstance(data.get("message"), str) or not data.get("message").strip():
        data["message"] = "这次没有形成可展示的结果。"
    recs = data.get("recommendations")
    if not isinstance(recs, list):
        data["recommendations"] = []
    else:
        cleaned = []
        for rec in recs:
            if not isinstance(rec, dict):
                continue
            store_id = rec.get("store_id")
            name = rec.get("name")
            if not store_id or not name:
                continue
            if allowed_store_ids is not None and store_id not in allowed_store_ids:
                continue
            cleaned.append(rec)
        data["recommendations"] = cleaned[:3]
    if not isinstance(data.get("notices"), list):
        data["notices"] = []
    return data


def fallback(trace_id: str | None = None) -> dict[str, Any]:
    return {
        "status": "error",
        "trace_id": trace_id or new_trace_id(),
        "intent": "unknown",
        "message": "这次结果没有通过校验。我不会编造价格、评分或评价，请换个说法再试一次。",
        "recommendations": [],
        "comparison": None,
        "route": None,
        "faq": None,
        "rankings": [],
        "suggestions": ["三里屯附近，两人吃饭，人均 100，不吃辣"],
        "slots": {},
        "notices": ["已拒绝输出未通过校验的内容"],
        "trace": {"degraded": True, "error_code": "SCHEMA_INVALID"},
    }


def validate_and_repair(payload: dict[str, Any], allowed_store_ids: set[str] | None = None) -> dict[str, Any]:
    if not schema_errors(payload):
        return payload
    repaired = repair_once(payload, allowed_store_ids)
    if schema_errors(repaired):
        return fallback(payload.get("trace_id") if isinstance(payload, dict) else None)
    repaired.setdefault("notices", [])
    if "结果格式已自动修正一次，没有新增事实。" not in repaired["notices"]:
        repaired["notices"].append("结果格式已自动修正一次，没有新增事实。")
    return repaired
