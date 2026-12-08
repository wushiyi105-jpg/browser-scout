import http.client
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import domain, server
from app.store import Store


class ContentPage(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b"<html><head><title>Fetched CRM</title></head><body><p>Fetched price 99 and seat 5</p></body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        return


def request(port, method, path, data=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {}
    body = None
    if data is not None:
        body = urllib.parse.urlencode(data)
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    conn.request(method, path, body=body, headers=headers)
    response = conn.getresponse()
    raw = response.read()
    result = response.status, dict(response.getheaders()), raw
    conn.close()
    return result


@pytest.fixture
def live(tmp_path):
    store = Store(tmp_path / "app.db")
    server.STORE = store
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd.server_port, store
    httpd.shutdown()
    httpd.server_close()
    server.STORE = None


def create_pack(port):
    status, headers, body = request(
        port,
        "POST",
        "/app/packs/create",
        {
            "topic": "三家 CRM 价格与坐席",
            "source_limit": "2",
            "fields": "price,seat",
            "sources": (
                "crm-a | https://a.example/pricing | A CRM | 官方定价页 | 5 | price=99;seat=5\n"
                "crm-b | https://b.example/pricing | B CRM | 官方定价页 | 3 | price=120;seat=8\n"
                "crm-c | https://c.example/pricing | C CRM | 代理商报价 | 2 | price=88"
            ),
        },
    )
    assert status == 303, body[:300]
    return headers["Location"].rsplit("/", 1)[-1].split("?", 1)[0]


def route_record(store, rid):
    record = store.get(rid)
    candidates = list(record["result"].get("candidates", []))
    selected = [item["id"] for item in candidates[:1]]
    excluded = [
        {"source_id": item["id"], "reason": "按字段完整度暂不采用"}
        for item in candidates
        if item["id"] not in selected
    ]
    plan = {
        "verdict": "needs_review" if excluded else "usable",
        "risk": "medium" if excluded else "low",
        "confidence": 0.9,
        "summary": "模型根据候选事实选定正式采用来源",
        "selected": selected,
        "excluded": excluded,
        "findings": [],
    }
    route = domain._plan_route(record["result"], plan)
    return store.update_result(rid, domain.apply_route(record["result"], route, "web-test-route"), record["version"])


def test_health_landing_and_help(live):
    port, _ = live
    status, _, body = request(port, "GET", "/api/health")
    assert status == 200
    assert b'"schema_version": 3' in body
    status, _, body = request(port, "GET", "/")
    assert status == 200 and b"Browser Scout" in body
    assert b"Browser Scout 0.3.0" in body
    status, _, body = request(port, "GET", "/help")
    assert status == 200 and "键盘".encode() in body


def test_create_detail_and_export_without_key_leak(live):
    port, _ = live
    rid = create_pack(port)
    status, _, body = request(port, "GET", f"/app/packs/{rid}")
    assert status == 200
    assert "三家 CRM 价格与坐席".encode() in body
    assert b"crm-c" in body
    assert "候选来源".encode() in body
    assert "尚未完成".encode() in body
    status, headers, body = request(port, "GET", f"/app/packs/{rid}/export")
    assert status == 409
    assert headers["Content-Type"].startswith("application/json")
    assert b'"model_routed": false' in body
    assert b"sk-" not in body


def test_form_validation_returns_400(live):
    port, _ = live
    status, _, body = request(
        port,
        "POST",
        "/app/packs/create",
        {"topic": "x", "source_limit": "10", "fields": "price", "sources": "bad"},
    )
    assert status == 400
    assert "来源格式".encode() in body


def test_settings_and_local_ai_is_rejected(live):
    port, store = live
    rid = create_pack(port)
    status, _, body = request(
        port,
        "POST",
        "/app/settings/ai",
        {
            "mode": "local",
            "base_url": "https://example.invalid/v1",
            "model_name": "local-rules",
            "timeout_seconds": "5",
            "max_output_tokens": "128",
            "daily_limit": "3",
        },
    )
    assert status == 200 and "设置已保存".encode() in body
    status, _, body = request(port, "POST", f"/app/packs/{rid}/ai/judge", {})
    assert status == 400
    assert "本地规则".encode() in body
    assert store.list_runs(rid) == []


def test_settings_byok_key_is_never_rendered(live):
    port, store = live
    create_pack(port)
    status, _, body = request(
        port,
        "POST",
        "/app/settings/ai",
        {
            "mode": "byok",
            "base_url": "https://example.invalid/v1",
            "model_name": "synthetic",
            "timeout_seconds": "5",
            "max_output_tokens": "128",
            "daily_limit": "3",
            "api_key": "sk-ui-test-secret",
        },
    )
    assert status == 200
    assert b"sk-ui-test-secret" not in body
    settings = store.public_settings()
    assert settings["has_key"] is True
    assert settings["key_fingerprint"]


def test_fetch_route_records_evidence_and_export(live):
    port, store = live
    content = ThreadingHTTPServer(("127.0.0.1", 0), ContentPage)
    threading.Thread(target=content.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{content.server_port}"
        status, headers, body = request(
            port,
            "POST",
            "/app/packs/create",
            {
                "topic": "可读取来源",
                "source_limit": "1",
                "fields": "price,seat",
                "allow_origins": base,
                "sources": f"crm-a | {base}/pricing | A CRM | 官方页 | 5 | price=99;seat=5",
            },
        )
        assert status == 303, body[:300]
        rid = headers["Location"].rsplit("/", 1)[-1].split("?", 1)[0]
        route_record(store, rid)
        status, location, body = request(port, "POST", f"/app/packs/{rid}/fetch", {})
        assert status == 303, body[:300]
        record = store.get(rid)
        fetch = record["result"]["selected"][0]["fetch"]
        assert fetch["status"] == "fetched"
        assert "Fetched price" in fetch["excerpt"]
        assert len(fetch["sha256"]) == 64
        status, _, detail = request(port, "GET", f"/app/packs/{rid}")
        assert status == 200 and "已读取".encode() in detail
        status, _, evidence = request(port, "GET", f"/app/packs/{rid}/evidence/crm-a")
        assert status == 200 and fetch["sha256"][:12].encode() in evidence
        status, _, exported = request(port, "GET", f"/app/packs/{rid}/export")
        assert status == 200 and fetch["sha256"].encode() in exported
        assert b'"fetch_summary"' in exported
        assert b"sk-" not in exported
    finally:
        content.shutdown()
        content.server_close()


def test_404_and_bad_record(live):
    port, _ = live
    status, _, body = request(port, "GET", "/app/packs/notfound")
    assert status == 404
    assert "不存在".encode() in body
    status, _, body = request(port, "GET", "/app/packs/create/export")
    assert status == 404


def test_ui_contains_responsive_and_keyboard_rules(live):
    port, _ = live
    _, _, body = request(port, "GET", "/")
    text = body.decode("utf-8")
    assert "@media(max-width:950px)" in text
    assert "@media(max-width:680px)" in text
    assert "@media(max-width:380px)" in text
    assert "focus-visible" in text
    assert "outline:3px" in text
    assert 'aria-label="主导航"' in text


def test_workbench_empty(live):
    port, _ = live
    status, _, body = request(port, "GET", "/app")
    assert status == 200
    assert "还没有调查记录".encode() in body
    assert domain.KIND.encode() not in body
