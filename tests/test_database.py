"""SQLite layer tests."""

from __future__ import annotations

from pathlib import Path

from database import db, favorites, history, settings, states, users


class FakeUser:
    def __init__(self, uid: int = 42) -> None:
        self.id = uid
        self.username = "tester"
        self.first_name = "Test"


def test_users_and_stats(tmp_path: Path) -> None:
    db.init_db(tmp_path / "test.db")
    record = users.ensure_user(FakeUser(), "en")
    assert record["tg_id"] == 42
    assert record["language"] == "en"
    users.set_language(42, "uz")
    assert users.language(42) == "uz"
    stats = users.stats(42)
    assert stats["requests"] == 0
    assert stats["favorites"] == 0
    assert users.global_stats()["users"] == 1


def test_history_and_favorites(tmp_path: Path) -> None:
    db.init_db(tmp_path / "test.db")
    users.ensure_user(FakeUser())
    history_id = history.add(42, "qr", "hello", "result", file_id="abc", file_type="photo")
    item = history.get(42, history_id)
    assert item["tool"] == "qr"
    assert history.count(42) == 1
    favorites_id = favorites.add(42, "qr", "title", payload="x", file_id="abc")
    assert favorites.count(42) == 1
    assert favorites.get(42, favorites_id)["title"] == "title"
    assert favorites.delete(42, favorites_id)
    assert favorites.count(42) == 0
    history.clear(42)
    assert history.count(42) == 0


def test_settings_and_states(tmp_path: Path) -> None:
    db.init_db(tmp_path / "test.db")
    users.ensure_user(FakeUser())
    settings.set(42, "theme", "dark")
    assert settings.get(42, "theme") == "dark"
    states.set(42, "assistant", "chat", {"history": [{"role": "user", "text": "hi"}]})
    state = states.get(42)
    assert state["tool"] == "assistant"
    assert state["data"]["history"][0]["text"] == "hi"
    states.update(42, {"history": []}, step="idle")
    assert states.get(42)["step"] == "idle"
    states.clear(42)
    assert states.get(42) == {}
