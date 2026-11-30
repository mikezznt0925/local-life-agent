"""地图与搜索工具。认证失败不重试，限流按次数退避，失败后降级。"""

from __future__ import annotations

from app.catalog import KnowledgeBase
from app.geo import format_distance, haversine_m, to_gcj02


class ToolError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class ToolGateway:
    def __init__(self, kb: KnowledgeBase, faults: dict | None = None):
        self.kb = kb
        self.faults = faults or {}
        self.events: list[dict] = []

    def distance(self, origin: dict, store: dict) -> dict:
        return self._call("distance", lambda: self._distance(origin, store))

    def route(self, origin: dict, store: dict) -> dict:
        return self._call("route", lambda: self._route(origin, store))

    def search_rankings(self, city: str | None, category: str | None, theme: str | None, area: str | None) -> dict:
        return self._call("search", lambda: self._search(city, category, theme, area))

    def _fault_for(self, name: str) -> str | None:
        if name in self.faults:
            return self.faults[name]
        if name in {"distance", "route"}:
            return self.faults.get("map")
        return None

    def _call(self, name: str, fn):
        fault = self._fault_for(name)
        if fault == "auth_fail":
            self.events.append({"name": name, "status": "error", "error_code": "AUTH", "attempts": 1})
            raise ToolError("AUTH", f"{name} 认证失败，已停止重试")
        if fault in {"timeout", "429"}:
            code = "TIMEOUT" if fault == "timeout" else "429"
            self.events.append({"name": name, "status": "error", "error_code": code, "attempts": 2})
            raise ToolError(code, f"{name} 已重试一次并停止")
        try:
            value = fn()
        except Exception as exc:  # noqa: BLE001
            self.events.append({"name": name, "status": "error", "error_code": "TOOL", "attempts": 1})
            raise ToolError("TOOL", str(exc)) from exc
        self.events.append({"name": name, "status": "ok", "attempts": 1, "elapsed_ms": 1})
        return value

    def _point(self, row: dict) -> tuple[float, float]:
        return to_gcj02(row["lng"], row["lat"], row.get("coord_system") or "GCJ-02")

    def _distance(self, origin: dict, store: dict) -> dict:
        olng, olat = self._point(origin)
        slng, slat = self._point(store)
        meters = haversine_m(olng, olat, slng, slat)
        return {
            "distance_m": meters,
            "distance_type": "straight_line",
            "coord_system": "GCJ-02",
            "text": format_distance(meters),
        }

    def _route(self, origin: dict, store: dict) -> dict:
        distance = self._distance(origin, store)
        lng, lat = self._point(store)
        name = store["branch_name"]
        nav = f"https://uri.amap.com/marker?position={lng:.6f},{lat:.6f}&name={name}&coordinate=gaode&callnative=0"
        return {
            "origin_name": origin["name"],
            "destination_store_id": store["store_id"],
            "destination_name": name,
            "destination_address": store["address"],
            "straight_line_m": distance["distance_m"],
            "distance_type": "straight_line",
            "duration_s": None,
            "duration_note": "未取得规划路线，不估算到达时间",
            "nav_url": nav,
            "coord_system": "GCJ-02",
            "mode_note": "演示环境只提供直线距离和高德坐标点，不把直线距离写成步行或驾车路线",
        }

    def _search(self, city: str | None, category: str | None, theme: str | None, area: str | None) -> dict:
        rows = []
        for ranking in self.kb.rankings:
            if city and ranking["city"] != city:
                continue
            if category and ranking["category"] != category and theme is None:
                continue
            if area and ranking["business_area"] not in {None, area}:
                continue
            blob = f"{ranking['title']} {ranking['theme']} {ranking['business_area'] or ''}"
            if theme and theme not in blob and theme not in (ranking["theme"] or ""):
                continue
            rows.append(ranking)
        return {"rankings": rows, "live": False}
