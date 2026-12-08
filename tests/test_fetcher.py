import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app import domain, fetcher


class SourceSite(BaseHTTPRequestHandler):
    requests: list[dict] = []

    def _send(self, status: int, body: bytes, content_type: str = "text/html; charset=utf-8") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        type(self).requests.append({"path": self.path, "host": self.headers.get("Host")})
        if self.path == "/ok":
            self._send(
                200,
                b"<html><head><title>Alpha pricing</title></head><body><h1>Alpha</h1><p>Price 99, seats 5. Readable evidence.</p></body></html>",
            )
        elif self.path == "/redirect-in":
            self.send_response(302)
            self.send_header("Location", "/ok")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path == "/redirect-out":
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{type(self).other_port}/outside")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path == "/missing":
            self._send(404, b"not found")
        elif self.path == "/large":
            self._send(200, b"x" * 70000)
        elif self.path == "/binary":
            self._send(200, b"\x89PNG\r\n\x1a\n", "image/png")
        elif self.path == "/slow":
            time.sleep(0.8)
            self._send(200, b"late")
        elif self.path == "/drip":
            body = b"<html><body>" + b"<p>slow drip</p>" * 60 + b"</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            for offset in range(0, len(body), 8):
                try:
                    self.wfile.write(body[offset : offset + 8])
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionAbortedError):
                    break
                time.sleep(0.05)
        elif self.path == "/drip-redirect":
            self.send_response(302)
            self.send_header("Location", "/drip")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self._send(404, b"unknown")

    def log_message(self, *args: object) -> None:
        return


class OutsideSite(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"no")

    def log_message(self, *args: object) -> None:
        return


def serve(handler) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_fetch_success_records_traceable_evidence():
    site = serve(SourceSite)
    try:
        base = f"http://127.0.0.1:{site.server_port}"
        result = fetcher.fetch(base + "/ok", [base])
        assert result["status"] == "fetched"
        assert result["final_url"] == base + "/ok"
        assert result["http_status"] == 200
        assert result["title"] == "Alpha pricing"
        assert "Price 99" in result["excerpt"]
        assert len(result["sha256"]) == 64
        assert result["fetched_at"]
        assert result["bytes"] > 0
    finally:
        site.shutdown()
        site.server_close()


def test_fetch_follows_in_scope_redirect_only():
    site = serve(SourceSite)
    outside = serve(OutsideSite)
    SourceSite.other_port = outside.server_port
    try:
        base = f"http://127.0.0.1:{site.server_port}"
        result = fetcher.fetch(base + "/redirect-in", [base])
        assert result["status"] == "fetched"
        assert result["final_url"] == base + "/ok"
        assert result["redirects"] == 1
        blocked = fetcher.fetch(base + "/redirect-out", [base])
        assert blocked["status"] == "blocked"
        assert "批准" in blocked["error"]
        assert blocked["final_url"].startswith("http://127.0.0.1:")
        assert blocked["final_url"].endswith("/outside")
    finally:
        site.shutdown()
        site.server_close()
        outside.shutdown()
        outside.server_close()


def test_fetch_reports_http_failure_timeout_size_and_type():
    site = serve(SourceSite)
    try:
        base = f"http://127.0.0.1:{site.server_port}"
        missing = fetcher.fetch(base + "/missing", [base])
        assert missing["status"] == "failed" and missing["http_status"] == 404
        slow = fetcher.fetch(base + "/slow", [base], timeout=0.15)
        assert slow["status"] == "timeout"
        large = fetcher.fetch(base + "/large", [base], max_bytes=1000)
        assert large["status"] == "too_large"
        binary = fetcher.fetch(base + "/binary", [base])
        assert binary["status"] == "unsupported"
        out = fetcher.fetch(base + "/ok", ["http://other.example"])
        assert out["status"] == "blocked"
    finally:
        site.shutdown()
        site.server_close()


def test_fetch_enforces_total_deadline_across_redirect_and_drip_body():
    site = serve(SourceSite)
    try:
        base = f"http://127.0.0.1:{site.server_port}"
        for path in ("/drip", "/drip-redirect"):
            started = time.monotonic()
            result = fetcher.fetch(base + path, [base], timeout=0.25)
            elapsed = time.monotonic() - started
            assert result["status"] == "timeout", (path, result)
            assert "总时限" in result["error"]
            assert 0.15 <= elapsed < 1.5, (path, elapsed)
            assert result["http_status"] == 200
            assert result["bytes"] > 0
            assert result["sha256"] == ""
        assert result["redirects"] == 1
        assert result["final_url"].endswith("/drip")
    finally:
        site.shutdown()
        site.server_close()


def test_domain_fetch_merge_marks_manual_and_errors(monkeypatch):
    created = domain.create(
        {
            "topic": "CRM",
            "source_limit": "1",
            "fields": "price",
            "sources": (
                "a | https://a.example | A | 手工 | 5 | price=1\n"
                "b | https://b.example | B | 手工 | 4 | price=2"
            ),
            "allow_origins": "https://a.example",
        }
    )
    assert created["allowed_origins"] == ["https://a.example:443"]
    assert created["fetch_summary"] == {"manual": 2}

    def fake_fetch(url, origins, timeout=4.0):
        if url.endswith("a.example"):
            return {
                "status": "fetched",
                "label": "已读取",
                "requested_url": url,
                "final_url": url,
                "fetched_at": "2026-12-07T00:00:00+00:00",
                "http_status": 200,
                "content_type": "text/html",
                "bytes": 10,
                "sha256": "a" * 64,
                "title": "A",
                "excerpt": "A price 1",
                "error": "",
                "redirects": 0,
            }
        return {
            "status": "failed",
            "label": "读取失败",
            "requested_url": url,
            "final_url": url,
            "fetched_at": "2026-12-07T00:00:00+00:00",
            "http_status": 500,
            "content_type": "text/html",
            "bytes": 0,
            "sha256": "",
            "title": "",
            "excerpt": "",
            "error": "HTTP 500",
            "redirects": 0,
        }

    monkeypatch.setattr(domain.fetcher, "fetch", fake_fetch)
    plan = {
        "verdict": "usable",
        "risk": "low",
        "confidence": 0.9,
        "summary": "模型选定 A，舍弃 B",
        "selected": ["a"],
        "excluded": [{"source_id": "b", "reason": "按字段完整度暂不采用"}],
        "findings": [],
    }
    routed = domain.apply_route(created, domain._plan_route(created, plan), "test-route")
    updated = domain.fetch_sources({"id": "r1", "result": routed}, timeout=0.2)
    assert updated["fetch_summary"] == {"fetched": 1, "failed": 1}
    assert updated["fetch_summary"].get("manual", 0) == 0
    assert updated["status"] == "needs_review"
    assert updated["selected"][0]["fetch"]["status"] == "fetched"
    assert updated["excluded"][0]["fetch"]["status"] == "failed"
    generated = domain.local_output("generate", {"id": "r1", "result": updated}, [])
    assert "可回查来源证据" in generated["markdown"]
    assert "手工" in generated["markdown"] or "读取失败" in generated["markdown"]
    assert updated["checks"][4]["ok"] is False
    snapshot = domain.snapshot(updated)
    assert snapshot["fetch_summary"]["fetched"] == 1
    assert "api_key" not in json.dumps(snapshot)
