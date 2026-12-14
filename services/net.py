"""SSRF-safe HTTP helpers, link analysis and speed test."""

from __future__ import annotations

import ipaddress
import re
import socket
import ssl
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpx

import config
from utils.validators import validate_public_url

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
MAX_REDIRECTS = 5
SHORTENERS = {
    "bit.ly",
    "tinyurl.com",
    "t.co",
    "goo.gl",
    "is.gd",
    "cutt.ly",
    "rb.gy",
    "shorturl.at",
    "clck.ru",
}
SUSPICIOUS_TLDS = {".zip", ".mov", ".top", ".xyz", ".click", ".rest", ".fit", ".work"}


class NetError(RuntimeError):
    pass


class _TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in {"script", "style", "noscript", "svg", "nav", "footer", "header"}:
            self.skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in {"p", "div", "br", "li", "h1", "h2", "h3", "tr"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in {"script", "style", "noscript", "svg", "nav", "footer", "header"}:
            self.skip = max(0, self.skip - 1)
        elif tag == "title":
            self._in_title = False
        elif tag in {"p", "div", "li", "h1", "h2", "h3", "tr"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self.skip:
            self.parts.append(data)


def html_to_text(markup: str, max_chars: int = 20000) -> tuple[str, str]:
    parser = _TextParser()
    try:
        parser.feed(markup)
    except Exception:  # noqa: BLE001 - malformed HTML is common
        pass
    text = re.sub(r"[ \t]+", " ", "\n".join(parser.parts))
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    title = re.sub(r"\s+", " ", parser.title).strip()
    return title, text[:max_chars]


def _client() -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(12, connect=6),
        follow_redirects=False,
        headers={"User-Agent": USER_AGENT, "Accept-Language": "ru,en;q=0.8"},
    )


def _read_limited(response: httpx.Response, limit: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_bytes():
        chunks.append(chunk)
        total += len(chunk)
        if total >= limit:
            break
    return b"".join(chunks)[:limit]


def _tls_info(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https":
        return ""
    host = parts.hostname or ""
    try:
        context = ssl.create_default_context()
        with socket.create_connection((host, parts.port or 443), timeout=6) as sock:
            with context.wrap_socket(sock, server_hostname=host) as tls:
                cert = tls.getpeercert()
        not_after = cert.get("notAfter", "")
        issuer = dict(x[0] for x in cert.get("issuer", []) if x)
        org = issuer.get("organizationName") or issuer.get("commonName") or "?"
        if not_after:
            expiry = datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z").replace(
                tzinfo=timezone.utc
            )
            days = (expiry - datetime.now(timezone.utc)).days
            return f"{org}; истекает через {days} дн."
        return org
    except Exception:  # noqa: BLE001 - certificate parsing is best-effort
        return ""


def safe_browsing(url: str) -> bool | None:
    if not config.SAFE_BROWSING_KEY:
        return None
    payload = {
        "client": {"clientId": "media-hub-bot", "clientVersion": "2.0"},
        "threatInfo": {
            "threatTypes": [
                "MALWARE",
                "SOCIAL_ENGINEERING",
                "UNWANTED_SOFTWARE",
                "POTENTIALLY_HARMFUL_APPLICATION",
            ],
            "platformTypes": ["ANY_PLATFORM"],
            "threatEntryTypes": ["URL"],
            "threatEntries": [{"url": url}],
        },
    }
    try:
        response = httpx.post(
            "https://safebrowsing.googleapis.com/v4/threatMatches:find",
            params={"key": config.SAFE_BROWSING_KEY},
            json=payload,
            timeout=10,
        )
        if response.status_code != 200:
            return None
        return not bool(response.json().get("matches"))
    except httpx.HTTPError:
        return None


def analyze_link(url: str) -> dict:
    validate_public_url(url)
    chain: list[dict] = []
    current = url
    title = ""
    body_sample = b""
    content_type = ""
    status = 0
    server = ""
    with _client() as client:
        for _ in range(MAX_REDIRECTS + 1):
            try:
                with client.stream(
                    "GET", current, headers={"Range": "bytes=0-131071"}
                ) as response:
                    status = response.status_code
                    content_type = response.headers.get("content-type", "")
                    server = response.headers.get("server", "")
                    body_sample = _read_limited(response, 131072)
                    location = response.headers.get("location")
            except httpx.HTTPError as exc:
                raise NetError(str(exc)) from exc
            chain.append({"url": current, "status": status})
            if location and 300 <= status < 400:
                current = urljoin(current, location)
                validate_public_url(current)
                continue
            break

    if "html" in content_type or body_sample.lstrip().startswith(b"<"):
        html = body_sample.decode("utf-8", "replace")
        title, _ = html_to_text(html, max_chars=1000)

    host = (urlsplit(current).hostname or "").lower()
    reasons: list[str] = []
    if urlsplit(current).scheme != "https":
        reasons.append("нет HTTPS")
    if len(chain) > 3:
        reasons.append("много редиректов")
    if host in SHORTENERS:
        reasons.append("сокращатель ссылок")
    if any(host.endswith(tld) for tld in SUSPICIOUS_TLDS):
        reasons.append("подозрительная зона")
    if host.startswith("xn--") or ".xn--" in host:
        reasons.append("punycode-домен")
    if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", host):
        reasons.append("ссылка на IP-адрес")

    ip = ""
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
        for info in infos:
            candidate = ipaddress.ip_address(info[4][0])
            if not candidate.is_private:
                ip = str(candidate)
                break
    except OSError:
        pass

    return {
        "input": url,
        "final": current,
        "status": status,
        "content_type": content_type,
        "server": server,
        "title": title[:200],
        "chain": chain,
        "https": urlsplit(current).scheme == "https",
        "ip": ip,
        "tls": _tls_info(current),
        "reasons": reasons,
        "safe_browsing": safe_browsing(current),
    }


def fetch_article_text(url: str, max_chars: int = 15000) -> tuple[str, str]:
    validate_public_url(url)
    current = url
    with _client() as client:
        for _ in range(MAX_REDIRECTS + 1):
            try:
                with client.stream("GET", current) as response:
                    if 300 <= response.status_code < 400:
                        location = response.headers.get("location")
                        if not location:
                            raise NetError("redirect without location")
                        current = urljoin(current, location)
                        validate_public_url(current)
                        continue
                    if response.status_code >= 400:
                        raise NetError(f"http {response.status_code}")
                    raw = _read_limited(response, 524288)
                    break
            except httpx.HTTPError as exc:
                raise NetError(str(exc)) from exc
        else:
            raise NetError("too many redirects")

    encoding = "utf-8"
    match = re.search(r"charset=([\w-]+)", _headers_charset(raw))
    if match:
        encoding = match.group(1)
    try:
        html = raw.decode(encoding, "replace")
    except LookupError:
        html = raw.decode("utf-8", "replace")
    title, text = html_to_text(html, max_chars=max_chars)
    return title, text


def _headers_charset(raw: bytes) -> str:
    head = raw[:2048].decode("ascii", "ignore")
    match = re.search(r"<meta[^>]+charset=[\"']?([\w-]+)", head, re.IGNORECASE)
    return f"charset={match.group(1)}" if match else ""


def run_speedtest() -> dict:
    try:
        import speedtest
    except ImportError as exc:
        raise NetError("speedtest-cli is not installed") from exc
    try:
        client = speedtest.Speedtest(secure=True)
        client.get_best_server()
        down = client.download() / 1_000_000
        up = client.upload() / 1_000_000
        ping = client.results.ping
        server = client.results.server
        return {
            "download": down,
            "upload": up,
            "ping": ping,
            "server": f"{server.get('name', '?')} ({server.get('country', '?')})",
        }
    except Exception as exc:  # noqa: BLE001 - speedtest raises many types
        raise NetError(str(exc)) from exc
