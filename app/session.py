"""会话槽位与长期偏好。精确定位不进入长期记忆。"""

from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta

CST = timezone(timedelta(hours=8))

SLOT_KEYS = (
    "city",
    "location",
    "category",
    "subcategory",
    "people",
    "budget_value",
    "budget_type",
    "radius_m",
    "preferences",
    "exclusions",
    "visit_time",
    "wants_nearby",
)


def empty_slots() -> dict:
    return {
        "city": None,
        "location": None,
        "category": None,
        "subcategory": None,
        "people": None,
        "budget_value": None,
        "budget_type": None,
        "radius_m": None,
        "preferences": [],
        "exclusions": [],
        "visit_time": None,
        "wants_nearby": False,
    }


def constraint_signature(slots: dict) -> tuple:
    return (
        slots.get("city"),
        slots.get("location"),
        slots.get("category"),
        slots.get("subcategory"),
        slots.get("people"),
        slots.get("budget_value"),
        slots.get("budget_type"),
        slots.get("radius_m"),
        tuple(slots.get("preferences") or []),
        tuple(slots.get("exclusions") or []),
        slots.get("visit_time"),
        bool(slots.get("wants_nearby")),
    )


@dataclass
class Session:
    session_id: str
    user_id: str = "demo-user"
    slots: dict = field(default_factory=empty_slots)
    candidates: list = field(default_factory=list)
    list_version: int = 0
    shown_ids: list = field(default_factory=list)
    selected_store_id: str | None = None
    selected_package_id: str | None = None
    clarify_streak: int = 0
    history: list = field(default_factory=list)
    feedback: list = field(default_factory=list)
    tool_faults: dict = field(default_factory=dict)
    summary: str = ""
    long_term_applied: bool = False

    def remember(self, role: str, text: str) -> None:
        self.history.append({"role": role, "text": text})
        if len(self.history) > 10:
            dropped = self.history[:-10]
            self.history = self.history[-10:]
            self.summary = f"更早的 {len(dropped)} 轮已摘要。当前硬约束仍以槽位为准。"

    def reset_conversation(self) -> None:
        self.slots = empty_slots()
        self.candidates = []
        self.list_version = 0
        self.shown_ids = []
        self.selected_store_id = None
        self.selected_package_id = None
        self.clarify_streak = 0
        self.history = []
        self.summary = ""
        self.feedback = []
        self.long_term_applied = True


@dataclass
class LongTermMemory:
    consented: bool = False
    consented_at: str | None = None
    preferences: list = field(default_factory=list)
    deleted: bool = False

    def save(self, labels: list[str], now: datetime) -> None:
        self.consented = True
        self.deleted = False
        self.consented_at = now.isoformat()
        for label in labels:
            if label not in self.preferences:
                self.preferences.append(label)

    def wipe(self) -> None:
        self.consented = False
        self.consented_at = None
        self.preferences = []
        self.deleted = True

    def public(self) -> dict:
        return {
            "consented": self.consented,
            "consented_at": self.consented_at,
            "preferences": list(self.preferences),
            "deleted": self.deleted,
        }


class MemoryStore:
    def __init__(self):
        self.sessions: dict[str, Session] = {}
        self.long_term: dict[str, LongTermMemory] = {}

    def get_session(self, session_id: str | None, user_id: str = "demo-user") -> Session:
        if not session_id or session_id not in self.sessions:
            session_id = session_id or uuid.uuid4().hex[:12]
            self.sessions[session_id] = Session(session_id=session_id, user_id=user_id)
        return self.sessions[session_id]

    def long_term_for(self, user_id: str) -> LongTermMemory:
        if user_id not in self.long_term:
            self.long_term[user_id] = LongTermMemory()
        return self.long_term[user_id]

    def apply_long_term(self, session: Session) -> list[str]:
        memory = self.long_term_for(session.user_id)
        if not memory.consented or memory.deleted:
            return []
        applied = []
        for label in memory.preferences:
            if label == "不吃辣" and "spicy" not in session.slots["exclusions"]:
                session.slots["exclusions"].append("spicy")
                applied.append(label)
            elif label == "不吃海鲜" and "seafood" not in session.slots["exclusions"]:
                session.slots["exclusions"].append("seafood")
                applied.append(label)
            elif label == "带小孩" and "kid" not in session.slots["preferences"]:
                session.slots["preferences"].append("kid")
                applied.append(label)
            elif label == "约会" and "date" not in session.slots["preferences"]:
                session.slots["preferences"].append("date")
                applied.append(label)
        return applied


MEMORY = MemoryStore()


def slots_public(slots: dict) -> dict:
    data = copy.deepcopy(slots)
    return data


def now_cst() -> datetime:
    return datetime.now(CST)
