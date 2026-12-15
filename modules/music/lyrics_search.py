"""Reverse lyrics search: find songs by a remembered line.

The module only returns song metadata (title, artist, album, link) and an
explainable match score. It never returns or stores full lyrics. Sources are
pluggable: add a class with ``name`` and ``search(query)`` and register it in
``SOURCES``.
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import asdict, dataclass
from typing import Protocol
from urllib.parse import quote_plus, urlsplit

import httpx

import config

MIN_QUERY_LENGTH = 3
MAX_QUERY_LENGTH = 300
DEFAULT_LIMIT = 12
LRCLIB_URL = "https://lrclib.net/api/search"
GENIUS_URL = "https://api.genius.com/search"
USER_AGENT = "MediaHubBot/2.0 (free Telegram media toolkit)"
MIN_SCORE = 0.45

_WORD_RE = re.compile(r"[\w']+", re.UNICODE)


class LyricsError(RuntimeError):
    """Base class for user-facing reverse-search failures."""


class EmptyQuery(LyricsError):
    pass


class QueryTooShort(LyricsError):
    pass


class QueryTooLong(LyricsError):
    pass


class NoResults(LyricsError):
    pass


class RateLimited(LyricsError):
    pass


class SourceUnavailable(LyricsError):
    pass


class UpstreamTimeout(LyricsError):
    pass


class MissingToken(LyricsError):
    pass


@dataclass
class LyricsMatch:
    source: str
    title: str
    artist: str
    album: str = ""
    duration: int | None = None
    url: str = ""
    score: float = 0.0
    match_note: str = ""
    source_id: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "LyricsMatch":
        allowed = {field: data.get(field) for field in cls.__dataclass_fields__}
        duration = allowed.get("duration")
        allowed["duration"] = int(duration) if duration not in (None, "") else None
        allowed["score"] = float(allowed.get("score") or 0.0)
        return cls(**{k: (v if v is not None else "") for k, v in allowed.items()})

    @property
    def audio_query(self) -> str:
        return f"{self.artist} - {self.title}".strip(" -")


@dataclass
class SearchOutcome:
    query: str
    matches: list[LyricsMatch]
    statuses: dict[str, str]

    @property
    def unavailable_sources(self) -> list[str]:
        return [name for name, state in self.statuses.items() if state not in {"ok", "empty"}]


class LyricsSource(Protocol):
    name: str

    def search(self, query: str) -> list[LyricsMatch]:  # pragma: no cover - protocol
        ...


def normalize(text: str) -> str:
    """Case-fold, strip punctuation and collapse whitespace."""
    value = unicodedata.normalize("NFKC", text or "").lower().replace("ё", "е")
    value = re.sub(r"[^\w\s']", " ", value, flags=re.UNICODE)
    return re.sub(r"\s+", " ", value).strip()


def _tokens(text: str) -> list[str]:
    return _WORD_RE.findall(normalize(text))


def validate_query(query: str) -> str:
    text = re.sub(r"\s+", " ", (query or "").strip())
    if not text:
        raise EmptyQuery
    if len(text) < MIN_QUERY_LENGTH:
        raise QueryTooShort
    if len(text) > MAX_QUERY_LENGTH:
        raise QueryTooLong
    if not _tokens(text):
        raise QueryTooShort
    return text


def score_match(query: str, lyrics: str, extra: str = "") -> tuple[float, str]:
    """How well a query is found in lyrics/metadata. 0..1, always explainable.

    We only compute numbers; matching lyric lines are never returned to users.
    """
    q_norm = normalize(query)
    if not q_norm:
        return 0.0, ""
    body = normalize(lyrics)
    raw_words = q_norm.split()
    q_words = raw_words if len(raw_words) == 1 else [w for w in raw_words if len(w) > 1] or raw_words
    body_words = set(body.split())
    extra_norm = normalize(extra)

    if q_norm and q_norm in body:
        coverage = 1.0
        note = "exact"
    else:
        coverage = sum(1 for word in q_words if word in body_words) / max(1, len(q_words))
        note = "partial" if coverage >= 0.5 else ""

    metadata_bonus = 0.0
    if extra_norm and any(word in extra_norm for word in q_words if len(word) > 2):
        metadata_bonus = 0.1
    score = min(1.0, coverage * (1.0 if body else 0.0) + metadata_bonus)
    return round(score, 3), note


def _client() -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(10, connect=5),
        follow_redirects=False,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )


def _get_json(url: str, params: dict, headers: dict | None = None) -> object:
    try:
        with _client() as client:
            response = client.get(url, params=params, headers=headers or {})
    except httpx.TimeoutException as exc:
        raise UpstreamTimeout(str(exc)) from exc
    except httpx.HTTPError as exc:
        raise SourceUnavailable(str(exc)) from exc
    if response.status_code == 429:
        raise RateLimited("HTTP 429")
    if response.status_code in {401, 403}:
        raise SourceUnavailable("HTTP 401/403")
    if response.status_code >= 500:
        raise SourceUnavailable(f"HTTP {response.status_code}")
    if response.status_code >= 400:
        raise SourceUnavailable(f"HTTP {response.status_code}")
    try:
        return response.json()
    except ValueError as exc:
        raise SourceUnavailable("invalid JSON") from exc


class LrclibSource:
    """Free, no-key LRCLIB API. Its search index also matches lyric text."""

    name = "lrclib"

    def search(self, query: str) -> list[LyricsMatch]:
        payload = _get_json(LRCLIB_URL, {"q": query})
        if not isinstance(payload, list):
            raise SourceUnavailable("unexpected LRCLIB response")
        matches: list[LyricsMatch] = []
        for item in payload[:60]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("trackName") or item.get("name") or "").strip()
            artist = str(item.get("artistName") or "").strip()
            if not title:
                continue
            album = str(item.get("albumName") or "").strip()
            lyrics = str(item.get("plainLyrics") or item.get("syncedLyrics") or "")
            score, note = score_match(query, lyrics, f"{title} {artist}")
            if not lyrics:
                continue
            if score < MIN_SCORE:
                continue
            duration = item.get("duration")
            try:
                duration_int = int(round(float(duration))) if duration is not None else None
            except (TypeError, ValueError):
                duration_int = None
            source_id = str(item.get("id") or "")
            url = f"https://lrclib.net/lyrics/{quote_plus(source_id)}" if source_id else "https://lrclib.net"
            matches.append(
                LyricsMatch(
                    source=self.name,
                    title=title[:200],
                    artist=artist[:200],
                    album=album[:200],
                    duration=duration_int,
                    url=url,
                    score=score,
                    match_note=note,
                    source_id=source_id,
                )
            )
        return matches


class GeniusSource:
    """Optional official Genius API adapter (metadata only, requires token)."""

    name = "genius"

    def search(self, query: str) -> list[LyricsMatch]:
        token = (config.GENIUS_TOKEN or "").strip()
        if not token:
            raise MissingToken("GENIUS_TOKEN is not configured")
        payload = _get_json(
            GENIUS_URL,
            {"q": query},
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        hits = ((payload or {}).get("response") or {}).get("hits") if isinstance(payload, dict) else None
        if not isinstance(hits, list):
            raise SourceUnavailable("unexpected Genius response")
        query_words = [word for word in normalize(query).split() if word]
        matches: list[LyricsMatch] = []
        for hit in hits[:20]:
            if not isinstance(hit, dict):
                continue
            result = hit.get("result") or {}
            if not isinstance(result, dict):
                continue
            title = str(result.get("title") or "").strip()
            artist = str((result.get("primary_artist") or {}).get("name") or "").strip()
            if not title:
                continue
            meta = normalize(f"{title} {artist}")
            overlap = (
                sum(1 for word in query_words if len(word) > 2 and word in meta)
                / max(1, len(query_words))
            )
            if overlap < 0.5:
                # A lyric line is not a title: don't pretend it's a match.
                continue
            url = str(result.get("url") or "").strip()
            parts = urlsplit(url)
            if parts.scheme != "https" or not (parts.hostname or "").endswith("genius.com"):
                url = ""
            matches.append(
                LyricsMatch(
                    source=self.name,
                    title=title[:200],
                    artist=artist[:200],
                    album="",
                    duration=None,
                    url=url,
                    score=round(0.5 + overlap * 0.5, 3),
                    match_note="metadata",
                    source_id=str(result.get("id") or ""),
                )
            )
        return matches


DEFAULT_SOURCES: tuple[LyricsSource, ...] = (LrclibSource(), GeniusSource())
SOURCES: list[LyricsSource] = list(DEFAULT_SOURCES)


def register_source(source: LyricsSource) -> None:
    """Add a source adapter at runtime (useful for tests and new providers)."""
    for index, existing in enumerate(SOURCES):
        if existing.name == source.name:
            SOURCES[index] = source
            return
    SOURCES.append(source)


def reset_sources() -> None:
    SOURCES[:] = list(DEFAULT_SOURCES)


def _status_for_error(exc: Exception) -> str:
    if isinstance(exc, MissingToken):
        return "no_token"
    if isinstance(exc, RateLimited):
        return "rate_limited"
    if isinstance(exc, UpstreamTimeout):
        return "timeout"
    return "unavailable"


def search_lyrics(
    query: str,
    sources: list[LyricsSource] | None = None,
    limit: int = DEFAULT_LIMIT,
    per_source: int = 48,
) -> SearchOutcome:
    """Query every configured source, merge/deduplicate and rank matches."""
    text = validate_query(query)
    active = list(SOURCES if sources is None else sources)
    statuses: dict[str, str] = {}
    collected: list[LyricsMatch] = []
    for source in active:
        try:
            found = source.search(text) or []
        except LyricsError as exc:
            statuses[source.name] = _status_for_error(exc)
            continue
        except Exception:  # noqa: BLE001 - one broken source must not kill search
            statuses[source.name] = "unavailable"
            continue
        statuses[source.name] = "ok" if found else "empty"
        collected.extend(found[:per_source])

    if not collected:
        if active and all(state == "rate_limited" for state in statuses.values()):
            raise RateLimited("all sources are rate limited")
        if active and all(state == "timeout" for state in statuses.values()):
            raise UpstreamTimeout("all sources timed out")
        if active and all(state not in {"ok", "empty"} for state in statuses.values()):
            raise SourceUnavailable("all sources failed")
        raise NoResults("nothing found")

    best: dict[tuple[str, str], LyricsMatch] = {}
    for match in collected:
        key = (normalize(match.title), normalize(match.artist))
        current = best.get(key)
        if current is None or match.score > current.score:
            best[key] = match
    ranked = sorted(
        best.values(),
        key=lambda item: (-item.score, (item.artist or "я").lower(), (item.title or "").lower()),
    )
    return SearchOutcome(query=text, matches=ranked[: max(1, limit)], statuses=statuses)


def safe_html(text: str) -> str:
    return html.escape(text or "")
