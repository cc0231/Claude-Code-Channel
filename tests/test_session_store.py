import session_store
from session_store import SessionStore

PLAN = {"session_id": "s1", "plan_status": "pending", "plan_msg_ts": "m1"}


def test_threads_survive_a_restart(tmp_path):
    path = tmp_path / "logs" / "sessions.json"
    SessionStore(path).put("1.0", PLAN)
    restarted = SessionStore(path)
    assert restarted.load() == 1
    assert restarted.claim_plan("1.0", "approved", "m1")["session_id"] == "s1"
    assert restarted.claim_plan("1.0", "approved", "m1") is None


def test_a_plan_is_only_claimed_by_its_own_button(tmp_path):
    store = SessionStore(tmp_path / "sessions.json")
    store.put("1.0", PLAN)
    assert store.claim_plan("1.0", "approved", "older") is None
    assert store.claim_plan("2.0", "approved", "m1") is None
    assert store.get("1.0")["plan_status"] == "pending"


def test_missing_or_damaged_file_starts_empty(tmp_path):
    path = tmp_path / "sessions.json"
    assert SessionStore(path).load() == 0
    path.write_text("{broken", encoding="utf-8")
    assert SessionStore(path).load() == 0


def test_only_the_newest_threads_are_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(session_store, "MAX_THREADS", 2)
    store = SessionStore(tmp_path / "sessions.json")
    for thread in ("1", "2", "1", "3"):
        store.put(thread, PLAN)
    assert list(store.threads) == ["1", "3"]
