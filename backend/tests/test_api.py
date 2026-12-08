import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app.api import routes
from app.core.auth import AuthUser, get_current_user
from app.core.config import settings
from app.main import app
from app.services import history, jobs

EVIDENCE = {"pods": {"healthy": True}, "logs": {}, "events": {}, "deployments": {}, "network": {}}
MISSING = "00000000-0000-0000-0000-000000000000"


@pytest.fixture(autouse=True)
def history_file(monkeypatch, tmp_path):
    """Keep tests away from the real history."""
    path = tmp_path / "new-folder" / "history.db"
    monkeypatch.setattr(settings, "HISTORY_DB_PATH", str(path))
    return path


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(jobs, "run_investigation", lambda kube, tracker: EVIDENCE)
    monkeypatch.setattr(jobs, "analyze", lambda evidence, kube=None: {"root_cause": "x", "confidence": 50})
    monkeypatch.setattr(routes.kubectl, "list_contexts", lambda: {"clusters": ["prod"], "current": "prod", "error": None})
    return TestClient(app, base_url="http://localhost:8000")


@pytest.fixture
def sign_in():
    """Make later requests come from another user, as a future login would."""

    def switch(user_id):
        app.dependency_overrides[get_current_user] = lambda: AuthUser(id=user_id)

    yield switch
    app.dependency_overrides.clear()


def run_to_completion(client, **body):
    """Start an investigation and poll until it finishes. Returns (id, status JSON)."""
    started = client.post("/investigations", json=body)
    assert started.status_code == 202, started.text
    investigation_id = started.json()["investigation_id"]
    for _ in range(200):
        status = client.get(f"/investigations/{investigation_id}").json()
        if not status["running"]:
            return investigation_id, status
        time.sleep(0.01)
    raise AssertionError("investigation did not finish")


def test_health(client):
    assert client.get("/health").status_code == 200


@pytest.mark.parametrize("host", ["evil.example", "192.168.1.20:8000", "localhost.evil.example", ""])
def test_only_answers_requests_addressed_to_this_machine(client, host):
    """No login, so other machines and DNS-rebinding websites must be turned away."""
    for method, path in [("GET", "/clusters"), ("GET", "/history"), ("POST", "/investigations")]:
        assert client.request(method, path, headers={"Host": host}).status_code == 400


@pytest.mark.parametrize("host", ["localhost:8000", "127.0.0.1:8000", "localhost"])
def test_answers_local_hosts(client, host):
    assert client.get("/clusters", headers={"Host": host}).status_code == 200


def test_other_websites_cannot_start_investigations(client):
    """A page can send a plain-text POST to localhost without asking first; JSON needs CORS approval."""
    evil = {"Origin": "https://evil.example"}
    assert client.post("/investigations", content="{}", headers={**evil, "Content-Type": "text/plain"}).status_code == 422
    assert client.post("/investigations", content="{}", headers=evil).status_code == 422
    preflight = client.options(
        "/investigations",
        headers={**evil, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"},
    )
    assert preflight.status_code == 400
    assert "access-control-allow-origin" not in client.get("/history", headers=evil).headers


def test_investigation_runs_in_background_and_returns_result(client):
    _, status = run_to_completion(client)
    assert status["result"]["status"] == "success"
    assert status["result"]["diagnosis"]["root_cause"] == "x"
    # Evidence collection is stubbed out here; the AI step is real.
    assert {s["name"]: s["status"] for s in status["steps"]}["AI Reasoning"] == "done"


def test_unknown_context_rejected(client):
    assert client.post("/investigations", json={"context": "not-a-cluster"}).status_code == 400


def test_per_user_running_limit(client, monkeypatch):
    monkeypatch.setattr(jobs.progress, "running_count", lambda owner_id: jobs.MAX_RUNNING_PER_USER)
    assert client.post("/investigations", json={}).status_code == 429


def test_crashed_job_finishes_with_error(client, monkeypatch):
    def boom(kube, tracker):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(jobs, "run_investigation", boom)
    _, status = run_to_completion(client)
    assert status["result"]["status"] == "error"
    assert "RuntimeError" in status["result"]["diagnosis"]["error"]


def test_history_keeps_the_diagnosis(client):
    assert client.get("/history").json() == []
    investigation_id, status = run_to_completion(client, context="prod")
    assert status["result"]["saved"] is True

    [item] = client.get("/history").json()
    assert item.pop("created_at").endswith("+00:00")
    assert item == {
        "id": investigation_id,
        "cluster_context": "prod",
        "status": "completed",
        "root_cause": "x",
        "confidence": 50,
    }
    entry = client.get(f"/history/{investigation_id}").json()
    assert entry["diagnosis"] == status["result"]["diagnosis"]
    assert entry["feedback"] is None


def test_history_lists_the_newest_ten_first(client):
    ids = [run_to_completion(client)[0] for _ in range(12)]
    assert [item["id"] for item in client.get("/history").json()] == ids[:1:-1]


def test_failed_analysis_is_saved_as_failed(client, monkeypatch):
    monkeypatch.setattr(jobs, "analyze", lambda evidence, kube=None: {"error": "no API key"})
    run_to_completion(client)
    assert client.get("/history").json()[0]["status"] == "failed"


def test_rating_again_keeps_the_note(client):
    investigation_id, _ = run_to_completion(client)
    url = f"/history/{investigation_id}"

    def send(**body):
        assert client.put(f"{url}/feedback", json=body).status_code == 204
        entry = client.get(url).json()
        return entry["feedback"], entry["feedback_note"]

    assert send(rating="not_helpful") == ("not_helpful", None)
    assert send(rating="not_helpful", note="wrong 'pod'") == ("not_helpful", "wrong 'pod'")
    assert send(rating="not_helpful") == ("not_helpful", "wrong 'pod'")
    assert send(rating="helpful") == ("helpful", "wrong 'pod'")
    assert send(rating="not_helpful", note="wrong cause") == ("not_helpful", "wrong cause")
    assert send(rating="not_helpful", note=None) == ("not_helpful", None)


@pytest.mark.parametrize("body", [{}, {"rating": "great"}, {"rating": "helpful", "note": "x" * 2001}])
def test_invalid_feedback_rejected(client, body):
    investigation_id, _ = run_to_completion(client)
    assert client.put(f"/history/{investigation_id}/feedback", json=body).status_code == 422


def test_missing_history_entry_is_404(client):
    assert client.get(f"/history/{MISSING}").status_code == 404
    assert client.put(f"/history/{MISSING}/feedback", json={"rating": "helpful"}).status_code == 404


def test_users_cannot_see_or_rate_each_others_investigations(client, sign_in):
    sign_in("user-1")
    investigation_id, _ = run_to_completion(client)

    sign_in("user-2")
    assert client.get(f"/investigations/{investigation_id}").status_code == 404
    assert client.get("/history").json() == []
    assert client.get(f"/history/{investigation_id}").status_code == 404
    assert client.put(f"/history/{investigation_id}/feedback", json={"rating": "helpful"}).status_code == 404

    sign_in("user-1")
    assert client.get(f"/history/{investigation_id}").json()["feedback"] is None


def test_broken_history_file_does_not_fail_the_investigation(client, history_file):
    history_file.parent.mkdir()
    history_file.write_text("this is not a database, just some text " * 50)
    _, status = run_to_completion(client)
    assert status["result"]["status"] == "success"
    assert status["result"]["saved"] is False

    response = client.get("/history", headers={"Origin": "http://localhost:3000"})
    assert response.status_code == 503
    # Without this header the browser hides the error from the UI.
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"


def test_unusable_history_folder_is_reported_not_raised(client, monkeypatch, tmp_path):
    (tmp_path / "file").write_text("")
    monkeypatch.setattr(settings, "HISTORY_DB_PATH", str(tmp_path / "file" / "history.db"))
    assert run_to_completion(client)[1]["result"]["saved"] is False
    assert client.get("/history").status_code == 503


def test_history_file_is_private_to_this_account(client, history_file):
    history_file.parent.mkdir(mode=0o755)  # a folder others can read
    client.get("/history")
    assert history_file.stat().st_mode & 0o077 == 0


def test_concurrent_saves_all_succeed():
    """Up to MAX_CONCURRENT_JOBS jobs may finish together, also on first use."""
    user = AuthUser(id="u")
    with ThreadPoolExecutor(8) as pool:
        saved = list(pool.map(lambda n: history.save_investigation(f"id-{n}", user, None, "completed", {"n": n}), range(60)))
    assert all(saved)
    with sqlite3.connect(history.database_path()) as db:
        stored = [json.loads(row[0])["n"] for row in db.execute("SELECT diagnosis FROM investigations")]
    assert sorted(stored) == list(range(60))
