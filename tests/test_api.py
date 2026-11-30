from fastapi.testclient import TestClient

from app.main import app


def test_chat_api_returns_trace_without_coordinates_in_log_shape():
    client = TestClient(app)
    created = client.post("/api/session")
    assert created.status_code == 200
    session_id = created.json()["session_id"]
    response = client.post("/api/chat", json={"session_id": session_id, "message": "三里屯附近，两人吃饭，人均 100，不吃辣", "user_id": "api-user"})
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["trace_id"]
    assert body["recommendations"]
    meta = client.get("/api/meta")
    assert meta.json()["dining"] >= 70
