"""本地可运行的推荐服务。"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.catalog import get_kb
from app.engine import WELCOME, handle_turn
from app.session import MEMORY, now_cst

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"
LOG_PATH = ROOT / "logs" / "traces.jsonl"

app = FastAPI(title="本地生活智能推荐", version="1.0.0")
app.mount("/static", StaticFiles(directory=STATIC), name="static")


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=500)
    session_id: str | None = None
    user_id: str = "demo-user"
    tool_faults: dict | None = None


def _log(session_id: str, payload: dict) -> None:
    trace = payload.get("trace") or {}
    record = {
        "trace_id": payload.get("trace_id"),
        "session_id": session_id,
        "status": payload.get("status"),
        "intent": payload.get("intent"),
        "evidence_ids": trace.get("evidence_ids") or [],
        "tools": trace.get("tools") or [],
        "degraded": trace.get("degraded", False),
        "error_code": trace.get("error_code"),
        "at": now_cst().isoformat(),
    }
    LOG_PATH.parent.mkdir(exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/meta")
def meta():
    return get_kb().counts()


@app.post("/api/session")
def create_session(user_id: str = "demo-user"):
    session = MEMORY.get_session(None, user_id)
    return {
        "session_id": session.session_id,
        "welcome": WELCOME,
        "suggestions": [
            "三里屯附近，两人吃饭，人均 100，不吃辣",
            "便宜一点，人均 80",
            "可以不提供定位吗",
        ],
        "meta": get_kb().counts(),
    }


@app.post("/api/session/{session_id}/reset")
def reset_session(session_id: str):
    session = MEMORY.get_session(session_id)
    session.reset_conversation()
    return {"session_id": session.session_id, "welcome": WELCOME}


@app.post("/api/chat")
def chat(body: ChatRequest):
    session = MEMORY.get_session(body.session_id, body.user_id)
    if body.tool_faults is not None:
        session.tool_faults = body.tool_faults
    payload = handle_turn(session, body.message.strip(), memory=MEMORY, now=now_cst())
    payload["session_id"] = session.session_id
    _log(session.session_id, payload)
    return payload


@app.get("/api/session/{session_id}")
def read_session(session_id: str):
    session = MEMORY.sessions.get(session_id)
    if not session:
        return {"found": False}
    return {
        "found": True,
        "session_id": session.session_id,
        "slots": session.slots,
        "candidates": session.candidates,
        "list_version": session.list_version,
        "long_term": MEMORY.long_term_for(session.user_id).public(),
    }
