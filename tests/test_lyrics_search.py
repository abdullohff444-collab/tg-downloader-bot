"""Reverse lyrics search: validation, ranking, adapters and UI rendering."""

from __future__ import annotations

import pytest

from handlers import music_lyrics as ui
from modules.music import lyrics_search as core


LRCLIB_ITEM = {
    "id": 4442751,
    "trackName": "Never Gonna Give You Up",
    "artistName": "Rick Astley",
    "albumName": "Whenever You Need Somebody",
    "duration": 213.4,
    "plainLyrics": (
        "We're no strangers to love\n"
        "Never gonna give you up\nNever gonna let you down"
    ),
}


def test_validate_query_errors() -> None:
    with pytest.raises(core.EmptyQuery):
        core.validate_query("   ")
    with pytest.raises(core.QueryTooShort):
        core.validate_query("ab")
    with pytest.raises(core.QueryTooShort):
        core.validate_query("...")
    with pytest.raises(core.QueryTooLong):
        core.validate_query("x" * (core.MAX_QUERY_LENGTH + 1))
    assert core.validate_query("  Never   gonna  give you up ") == "Never gonna give you up"


def test_score_match_exact_partial_and_case() -> None:
    lyrics = "Never gonna give you up, never gonna let you down"
    exact, note = core.score_match("never gonna give you up", lyrics)
    assert exact >= 0.95 and note == "exact"
    partial, note = core.score_match("give you up tonight", lyrics)
    assert 0.45 <= partial < 1.0 and note == "partial"
    none, _ = core.score_match("совершенно другой текст", lyrics)
    assert none < 0.45
    # Metadata bonus alone can't pass the threshold.
    low, _ = core.score_match("Rick Astley", "совсем иной текст", "Rick Astley")
    assert low < 0.45


def test_lrclib_adapter(monkeypatch) -> None:
    monkeypatch.setattr(core, "_get_json", lambda *a, **k: [LRCLIB_ITEM])
    found = core.LrclibSource().search("never gonna give you up")
    assert len(found) == 1
    item = found[0]
    assert item.source == "lrclib"
    assert item.title == "Never Gonna Give You Up"
    assert item.artist == "Rick Astley"
    assert item.album == "Whenever You Need Somebody"
    assert item.duration == 213
    assert item.url == "https://lrclib.net/lyrics/4442751"
    assert item.score >= 0.95
    assert "lyrics" not in item.to_dict()


def test_lrclib_filters_non_matching_and_empty_lyrics(monkeypatch) -> None:
    payload = [
        {**LRCLIB_ITEM, "id": 1, "plainLyrics": "totally different words here"},
        {**LRCLIB_ITEM, "id": 2, "plainLyrics": ""},
        {"id": 3, "artistName": "No Title", "plainLyrics": "never gonna give you up"},
    ]
    monkeypatch.setattr(core, "_get_json", lambda *a, **k: payload)
    assert core.LrclibSource().search("never gonna give you up") == []


def test_lrclib_unexpected_payload(monkeypatch) -> None:
    monkeypatch.setattr(core, "_get_json", lambda *a, **k: {"error": "bad"})
    with pytest.raises(core.SourceUnavailable):
        core.LrclibSource().search("some lyric line")


class FakeSource:
    def __init__(self, name: str, result=None, error=None) -> None:
        self.name = name
        self.result = result or []
        self.error = error
        self.calls = 0

    def search(self, query: str):
        self.calls += 1
        if self.error:
            raise self.error
        return list(self.result)


def _match(title="Song", artist="Artist", score=0.8, source="fake"):
    return core.LyricsMatch(
        source=source, title=title, artist=artist, score=score, match_note="exact"
    )


def test_search_merges_dedupes_and_limits() -> None:
    first = FakeSource("one", [_match(score=0.6, source="one"), _match(title="Other", score=0.5, source="one")])
    second = FakeSource("two", [_match(score=0.9, source="two"), _match(title="Third", artist="B", score=0.3, source="two")])
    outcome = core.search_lyrics("some line", sources=[first, second], limit=2)
    assert [m.title for m in outcome.matches] == ["Song", "Other"]
    assert outcome.matches[0].score == 0.9 and outcome.matches[0].source == "two"
    assert outcome.statuses == {"one": "ok", "two": "ok"}
    assert outcome.query == "some line"


def test_search_handles_partial_source_failures() -> None:
    good = FakeSource("good", [_match()])
    limited = FakeSource("limited", error=core.RateLimited("429"))
    down = FakeSource("down", error=RuntimeError("boom"))
    outcome = core.search_lyrics("some line", sources=[limited, down, good])
    assert outcome.statuses == {"limited": "rate_limited", "down": "unavailable", "good": "ok"}
    assert len(outcome.matches) == 1


def test_search_all_failures_are_classified() -> None:
    with pytest.raises(core.RateLimited):
        core.search_lyrics(
            "some line", sources=[FakeSource("a", error=core.RateLimited()), FakeSource("b", error=core.RateLimited())]
        )
    with pytest.raises(core.UpstreamTimeout):
        core.search_lyrics(
            "some line", sources=[FakeSource("a", error=core.UpstreamTimeout()), FakeSource("b", error=core.UpstreamTimeout())]
        )
    with pytest.raises(core.SourceUnavailable):
        core.search_lyrics("some line", sources=[FakeSource("a", error=RuntimeError())])
    with pytest.raises(core.NoResults):
        core.search_lyrics("some line", sources=[FakeSource("a", []), FakeSource("b", [])])


def test_genius_missing_token_is_graceful(monkeypatch) -> None:
    monkeypatch.setattr(core.config, "GENIUS_TOKEN", "")
    with pytest.raises(core.MissingToken):
        core.GeniusSource().search("never gonna give you up")
    good = FakeSource("lrclib", [_match()])
    outcome = core.search_lyrics("never gonna give you up", sources=[core.GeniusSource(), good])
    assert outcome.statuses["genius"] == "no_token"
    assert len(outcome.matches) == 1


def test_genius_adapter_uses_metadata_only(monkeypatch) -> None:
    monkeypatch.setattr(core.config, "GENIUS_TOKEN", "token")
    payload = {
        "response": {
            "hits": [
                {
                    "result": {
                        "id": 1,
                        "title": "Never Gonna Give You Up",
                        "primary_artist": {"name": "Rick Astley"},
                        "url": "https://genius.com/Rick-astley-never-gonna-give-you-up-lyrics",
                    }
                },
                {
                    "result": {
                        "id": 2,
                        "title": "Unrelated Song",
                        "primary_artist": {"name": "Someone"},
                        "url": "https://genius.com/unrelated",
                    }
                },
            ]
        }
    }
    monkeypatch.setattr(core, "_get_json", lambda *a, **k: payload)
    found = core.GeniusSource().search("never gonna give you up")
    assert len(found) == 1
    assert found[0].source == "genius" and found[0].match_note == "metadata"
    assert found[0].url.startswith("https://genius.com/")


def test_registry_supports_new_adapters() -> None:
    core.reset_sources()
    extra = FakeSource("custom", [_match(source="custom")])
    try:
        core.register_source(extra)
        assert any(source.name == "custom" for source in core.SOURCES)
        outcome = core.search_lyrics("some line", sources=[extra])
        assert outcome.matches[0].source == "custom"
    finally:
        core.reset_sources()


def test_ui_list_rendering_pagination_and_no_lyrics() -> None:
    matches = [_match(title=f"Song {i}", score=0.9) for i in range(6)]
    text, markup = ui.render_list("ru", "never gonna", matches, 0)
    callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert "lyr:page:4" in callbacks
    assert "lyr:next" not in callbacks
    assert "lyr:open:0:0" in callbacks
    assert "lyr:new" in callbacks
    assert "m" in callbacks
    assert "Song 0" in text and "Показано 1–4 из 6" in text
    text2, markup2 = ui.render_list("en", "never gonna", matches, 4)
    callbacks2 = [b.callback_data for row in markup2.inline_keyboard for b in row]
    assert "lyr:page:0" in callbacks2
    assert "lyr:open:5:4" in callbacks2
    assert "Song 0" not in text2


def test_ui_detail_rendering_and_error_texts() -> None:
    match = _match(title="<Song>", score=0.8)
    match.url = "https://lrclib.net/lyrics/1"
    text, markup = ui.render_detail("ru", match, 5)
    callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert "&lt;Song&gt;" in text and "<Song>" not in text
    assert callbacks[0] == "lyr:audio:5"
    assert "lyr:page:4" in callbacks
    assert ui.friendly_error(core.NoResults(), "ru") == "Ничего не нашёл. Попробуйте другую строку или исправьте опечатки."
    assert ui.friendly_error(core.QueryTooShort(), "en").startswith("The line is too short")
    assert ui.friendly_error(core.RateLimited(), "uz").startswith("Manbaga")
