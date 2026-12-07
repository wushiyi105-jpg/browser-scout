"""Bounded, scope-checked page reads for user-approved sources.

Only http/https GET is supported. Redirects are followed manually and every hop
must stay inside the record's approved origins. Responses are capped by bytes,
time and accepted content types; no cookies, auth or outbound network discovery
are involved.
"""
from __future__ import annotations

import hashlib
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any, Iterable

MAX_BYTES = 65_536
MAX_REDIRECTS = 3
EXCERPT_CHARS = 320
ALLOWED_TYPES = ("text/html", "application/xhtml+xml", "text/plain")
USER_AGENT = "browser-scout/0.2.2 (+controlled source read)"

STATUS_LABEL = {
    "fetched": "已读取",
    "failed": "读取失败",
    "blocked": "超出批准范围",
    "unsupported": "不支持的内容类型",
    "too_large": "超过体积上限",
    "timeout": "读取超时",
    "manual": "手工录入",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def origin(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("URL 必须是 http 或 https 地址")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return f"{parsed.scheme}://{parsed.hostname.lower()}:{port}"


def normalize_origins(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if not text:
            continue
        if "://" not in text:
            text = "https://" + text
        key = origin(text)
        if key not in result:
            result.append(key)
    return result


class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "template", "svg"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title_parts: list[str] = []
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self._skip += 1
        if tag == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        text = data.strip()
        if not text or self._skip:
            return
        if self._in_title:
            self.title_parts.append(text)
        else:
            self.parts.append(text)


def _clean(text: str, limit: int) -> str:
    value = re.sub(r"\s+", " ", text).strip()
    return value[:limit]


def _decode(body: bytes, content_type: str) -> str:
    match = re.search(r"charset=([\w.-]+)", content_type, re.I)
    charset = match.group(1) if match else "utf-8"
    try:
        return body.decode(charset, "replace")
    except LookupError:
        return body.decode("utf-8", "replace")


def _result(status: str, requested: str, final: str, *, http_status: int = 0, **extra: Any) -> dict[str, Any]:
    item = {
        "status": status,
        "label": STATUS_LABEL[status],
        "requested_url": requested,
        "final_url": final,
        "fetched_at": _now(),
        "http_status": int(http_status),
        "content_type": "",
        "bytes": 0,
        "sha256": "",
        "title": "",
        "excerpt": "",
        "error": "",
        "redirects": 0,
    }
    item.update(extra)
    return item


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def _set_read_timeout(response: Any, remaining: float) -> None:
    """Keep each body read inside the same total deadline as connect/redirect."""
    raw = getattr(getattr(response, "fp", None), "raw", None)
    sock = getattr(raw, "_sock", None)
    if sock is None:
        return
    try:
        sock.settimeout(max(0.001, remaining))
    except OSError:
        return


def fetch(
    url: str,
    allowed_origins: Iterable[str],
    *,
    timeout: float = 4.0,
    max_bytes: int = MAX_BYTES,
    max_redirects: int = MAX_REDIRECTS,
) -> dict[str, Any]:
    """Read one URL inside the approved origins and return audit evidence."""
    requested = urllib.parse.urldefrag(url)[0]
    parsed_requested = urllib.parse.urlsplit(requested)
    if parsed_requested.username or parsed_requested.password:
        return _result("blocked", requested, requested, error="来源 URL 不得包含用户名或密码")
    try:
        allowed = set(normalize_origins(allowed_origins))
    except ValueError as exc:
        return _result("blocked", requested, requested, error=str(exc))
    current = requested
    redirects = 0
    started = time.monotonic()
    deadline = started + timeout
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    while True:
        try:
            if origin(current) not in allowed:
                return _result("blocked", requested, current, error="目标站点不在用户批准的来源范围内", redirects=redirects)
        except ValueError as exc:
            return _result("blocked", requested, current, error=str(exc), redirects=redirects)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return _result("timeout", requested, current, error=f"超过 {timeout:g} 秒总时限", redirects=redirects)
        request = urllib.request.Request(
            current,
            method="GET",
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9",
                "Connection": "close",
            },
        )
        try:
            response = opener.open(request, timeout=remaining)
        except urllib.error.HTTPError as exc:
            location = exc.headers.get("Location") if exc.headers else None
            if 300 <= int(exc.code) < 400 and location:
                if redirects >= max_redirects:
                    return _result("blocked", requested, current, http_status=int(exc.code), error="重定向次数超过上限", redirects=redirects)
                nxt = urllib.parse.urljoin(current, location)
                try:
                    if origin(nxt) not in allowed:
                        return _result(
                            "blocked",
                            requested,
                            nxt,
                            http_status=int(exc.code),
                            error="重定向目标不在用户批准的来源范围内",
                            redirects=redirects + 1,
                        )
                except ValueError as err:
                    return _result("blocked", requested, nxt, http_status=int(exc.code), error=str(err), redirects=redirects + 1)
                current = nxt
                redirects += 1
                continue
            return _result("failed", requested, current, http_status=int(exc.code), error=f"HTTP {exc.code}", redirects=redirects)
        except (socket.timeout, TimeoutError):
            return _result("timeout", requested, current, error=f"超过 {timeout:g} 秒总时限", redirects=redirects)
        except urllib.error.URLError as exc:
            reason = exc.reason
            if isinstance(reason, (socket.timeout, TimeoutError)):
                return _result("timeout", requested, current, error=f"超过 {timeout:g} 秒总时限", redirects=redirects)
            return _result("failed", requested, current, error=str(reason)[:240], redirects=redirects)
        except Exception as exc:  # network errors must remain explicit evidence
            return _result("failed", requested, current, error=str(exc)[:240], redirects=redirects)

        with response:
            http_status = int(getattr(response, "status", 0) or 0)
            content_type = str(response.headers.get("Content-Type", "")).split(";")[0].strip().lower()
            length = response.headers.get("Content-Length")
            if length and length.isdigit() and int(length) > max_bytes:
                return _result(
                    "too_large",
                    requested,
                    current,
                    http_status=http_status,
                    content_type=content_type,
                    bytes=int(length),
                    error=f"响应超过 {max_bytes} 字节上限",
                    redirects=redirects,
                )
            chunks: list[bytes] = []
            received = 0
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return _result(
                        "timeout",
                        requested,
                        current,
                        http_status=http_status,
                        content_type=content_type,
                        bytes=received,
                        error=f"超过 {timeout:g} 秒总时限",
                        redirects=redirects,
                    )
                _set_read_timeout(response, remaining)
                try:
                    chunk = response.read1(min(4096, max_bytes + 1 - received))
                except (socket.timeout, TimeoutError):
                    return _result(
                        "timeout",
                        requested,
                        current,
                        http_status=http_status,
                        content_type=content_type,
                        bytes=received,
                        error=f"超过 {timeout:g} 秒总时限",
                        redirects=redirects,
                    )
                except Exception as exc:
                    return _result(
                        "failed",
                        requested,
                        current,
                        http_status=http_status,
                        content_type=content_type,
                        bytes=received,
                        error=str(exc)[:240],
                        redirects=redirects,
                    )
                if not chunk:
                    break
                chunks.append(chunk)
                received += len(chunk)
                if received > max_bytes:
                    return _result(
                        "too_large",
                        requested,
                        current,
                        http_status=http_status,
                        content_type=content_type,
                        bytes=received,
                        error=f"响应超过 {max_bytes} 字节上限",
                        redirects=redirects,
                    )
            body = b"".join(chunks)
            if content_type and content_type not in ALLOWED_TYPES:
                return _result(
                    "unsupported",
                    requested,
                    current,
                    http_status=http_status,
                    content_type=content_type,
                    bytes=len(body),
                    sha256=hashlib.sha256(body).hexdigest(),
                    error=f"不读取 {content_type}，只接受文本网页",
                    redirects=redirects,
                )
            text = _decode(body, content_type)
            parser = _Text()
            try:
                parser.feed(text)
            except Exception:
                pass
            title = _clean(" ".join(parser.title_parts), 120)
            excerpt = _clean(" ".join(parser.parts), EXCERPT_CHARS)
            return _result(
                "fetched",
                requested,
                current,
                http_status=http_status,
                content_type=content_type or "text/html",
                bytes=len(body),
                sha256=hashlib.sha256(body).hexdigest(),
                title=title,
                excerpt=excerpt,
                redirects=redirects,
            )


def summarize(items: Iterable[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        status = str(item.get("status", "manual"))
        counts[status] = counts.get(status, 0) + 1
    return counts
