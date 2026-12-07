"""CI-only browser evidence for Browser Scout.

Starts the real HTTP handler with a temporary SQLite database, creates seeded
packs, runs local judge/explain/generate, then drives a synthetic
OpenAI-compatible model through the dirty and clean observation branches. No
real key, model, customer data or outbound network is used.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import re
import struct
import tempfile
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

from app import __version__, server
from app.store import Store


class SyntheticModel(BaseHTTPRequestHandler):
    calls = 0
    requests: list[dict] = []

    def _json(self, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) or b"{}")
        type(self).calls += 1
        auth = self.headers.get("Authorization", "")
        type(self).requests.append(
            {
                "path": self.path,
                "model": body.get("model"),
                "authorization_sha256": hashlib.sha256(auth.encode("utf-8")).hexdigest()[:16],
            }
        )
        prompt = json.loads(body["messages"][1]["content"])
        history = prompt.get("history", [])
        if not history:
            content = {"action": "list_excluded", "args": {}, "reason": "先确认舍弃数量"}
        elif history[-1]["tool"] == "list_excluded":
            excluded = history[-1]["result"].get("excluded", [])
            if excluded:
                content = {
                    "action": "source_detail",
                    "args": {"id": excluded[0]["id"]},
                    "reason": "按 list_excluded 的实际结果读取首个舍弃来源",
                }
            else:
                content = {"action": "field_policy", "args": {}, "reason": "没有舍弃，核对字段规则"}
        elif history[-1]["tool"] == "source_detail":
            content = {"action": "field_policy", "args": {}, "reason": "来源事实已读取，核对字段规则"}
        else:
            content = {"action": "finish", "args": {}, "reason": "工具结果已足够，结束观察"}
        self._json(
            {
                "choices": [{"message": {"content": json.dumps(content, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 6},
            }
        )

    def log_message(self, *args: object) -> None:
        return


class SourcePage(BaseHTTPRequestHandler):
    requests: list[str] = []
    outside_port = 0

    def _send(self, status: int, body: bytes, content_type: str = "text/html; charset=utf-8") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        type(self).requests.append(self.path)
        if self.path == "/alpha":
            self._send(
                200,
                "<html><head><title>Alpha pricing</title></head><body><h1>Alpha CRM</h1>"
                "<p>Official price is 99 per seat, minimum 5 seats. This sentence is the retrievable evidence.</p></body></html>".encode(),
            )
        elif self.path == "/beta":
            self._send(
                200,
                "<html><head><title>Beta pricing</title></head><body><h1>Beta CRM</h1>"
                "<p>Official price is 120 per seat, minimum 6 seats. Beta evidence excerpt.</p></body></html>".encode(),
            )
        elif self.path == "/missing":
            self._send(404, b"<html><body>not found</body></html>")
        elif self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{type(self).outside_port}/outside")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self._send(404, b"unknown")

    def log_message(self, *args: object) -> None:
        return


class OutsidePage(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"no")

    def log_message(self, *args: object) -> None:
        return


def png_size(data: bytes) -> tuple[int, int]:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise AssertionError("not a PNG")
    return struct.unpack(">II", data[16:24])


def post(port: int, path: str, data: dict[str, str] | None = None) -> tuple[int, str, str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    body = urllib.parse.urlencode(data or {})
    conn.request("POST", path, body=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
    response = conn.getresponse()
    text = response.read().decode("utf-8")
    result = (response.status, response.getheader("Location") or "", text)
    conn.close()
    return result


def get(port: int, path: str) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    conn.request("GET", path)
    response = conn.getresponse()
    data = response.read()
    status = response.status
    conn.close()
    return status, data


def capture(
    page,
    base: str,
    path: str,
    filename: str,
    out: Path,
    width: int,
    manifest: list[dict],
    *,
    check_overflow: bool = True,
) -> None:
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(base + path, wait_until="networkidle")
    if check_overflow:
        overflow = page.evaluate(
            """
            () => {
              const limit = window.innerWidth + 2;
              if (document.documentElement.scrollWidth <= limit) return [];
              return [...document.querySelectorAll('body *')]
                .filter(el => el.getBoundingClientRect().right > limit)
                .slice(0, 12)
                .map(el => `${el.tagName}.${el.className} right=${Math.round(el.getBoundingClientRect().right)} text=${(el.textContent || '').trim().slice(0, 40)}`);
            }
            """
        )
        if overflow:
            raise AssertionError(f"horizontal overflow at {width}px: {path} :: {overflow}")
    target = out / filename
    page.screenshot(path=str(target), full_page=True)
    data = target.read_bytes()
    pixel_width, pixel_height = png_size(data)
    manifest.append(
        {
            "file": filename,
            "path": path,
            "viewport": f"{width}x900",
            "pixels": f"{pixel_width}x{pixel_height}",
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    tmp = tempfile.TemporaryDirectory()
    synthetic = ThreadingHTTPServer(("127.0.0.1", 0), SyntheticModel)
    threading.Thread(target=synthetic.serve_forever, daemon=True).start()
    source_site = ThreadingHTTPServer(("127.0.0.1", 0), SourcePage)
    threading.Thread(target=source_site.serve_forever, daemon=True).start()
    outside_site = ThreadingHTTPServer(("127.0.0.1", 0), OutsidePage)
    threading.Thread(target=outside_site.serve_forever, daemon=True).start()
    SourcePage.outside_port = outside_site.server_port
    source_base = f"http://127.0.0.1:{source_site.server_port}"
    SourcePage.requests = []
    SyntheticModel.calls = 0
    SyntheticModel.requests = []
    store = Store(Path(tmp.name) / "app.db")
    server.STORE = store
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_port
    base = f"http://127.0.0.1:{port}"
    manifest: list[dict] = []
    try:
        def create(data: dict[str, str]) -> str:
            status, location, body = post(port, "/app/packs/create", data)
            if status != 303:
                raise AssertionError(f"create failed: {status} {body[:300]}")
            return location.rsplit("/", 1)[-1]

        dirty = create(
            {
                "topic": "三家 CRM 的价格与坐席",
                "source_limit": "2",
                "fields": "price,seat",
                "allow_origins": source_base,
                "sources": f"crm-a | {source_base}/alpha | A CRM | 官方定价页 | 5 | price=99;seat=5\n"
                f"crm-b | {source_base}/beta | B CRM | 官方定价页 | 5 | price=120;seat=6\n"
                f"crm-c | {source_base}/missing | C CRM | 代理商报价（失效页） | 4 | price=88;seat=8\n"
                f"crm-d | {source_base}/redirect | D CRM | 站外重定向页 | 3 | price=70;seat=2",
            }
        )
        clean = create(
            {
                "topic": "两家 CRM 的完整字段",
                "source_limit": "2",
                "fields": "price,seat",
                "sources": "crm-x | https://x.example/pricing | X CRM | 官方定价页 | 5 | price=79;seat=3\n"
                "crm-y | https://y.example/pricing | Y CRM | 官方定价页 | 4 | price=89;seat=4",
            }
        )
        create(
            {
                "topic": "单来源实验",
                "source_limit": "1",
                "fields": "price,seat",
                "sources": "crm-p | https://p.example/pricing | P CRM | 官方定价页 | 5 | price=59;seat=2\n"
                "crm-q | https://q.example/pricing | Q CRM | 官方定价页 | 3 | price=69;seat=3",
            }
        )
        if store.get(dirty)["result"]["excluded"][0]["id"] != "crm-c":
            raise AssertionError("seed dirty record did not exclude the fourth-priority source")
        if store.get(clean)["result"]["excluded"]:
            raise AssertionError("seed clean record should not exclude anything")

        status, location, body = post(port, f"/app/packs/{dirty}/fetch", {})
        if status != 303:
            raise AssertionError(f"fetch failed: {status} {body[:300]}")
        fetched_record = store.get(dirty)
        fetch_summary = fetched_record["result"]["fetch_summary"]
        if fetch_summary.get("fetched") != 2 or fetch_summary.get("failed") != 1 or fetch_summary.get("blocked") != 1:
            raise AssertionError(f"unexpected fetch summary: {fetch_summary}")
        fetched_sources = {
            item["id"]: item["fetch"]
            for item in [*fetched_record["result"]["selected"], *fetched_record["result"]["excluded"]]
        }
        if "Alpha" not in fetched_sources["crm-a"]["excerpt"]:
            raise AssertionError("successful fetch did not keep the page excerpt")
        if fetched_sources["crm-c"]["status"] != "failed":
            raise AssertionError("404 source was not marked failed")
        if fetched_sources["crm-d"]["status"] != "blocked":
            raise AssertionError("cross-origin redirect was not blocked")
        if not fetched_sources["crm-a"]["sha256"]:
            raise AssertionError("successful fetch has no content hash")

        local_settings = {
            "mode": "local",
            "base_url": "https://api.openai.com/v1",
            "model_name": "local-rules",
            "timeout_seconds": "5",
            "max_output_tokens": "256",
            "daily_limit": "40",
        }
        store.save_settings(local_settings)
        runs = {}
        for capability in ("judge", "explain", "generate"):
            status, location, body = post(port, f"/app/packs/{dirty}/ai/{capability}", {})
            if status != 303:
                raise AssertionError(f"{capability} failed: {status} {body[:200]}")
            runs[capability] = location.rsplit("/", 1)[-1]
        generated = store.get_run(runs["generate"])
        if not generated:
            raise AssertionError("generate run missing")
        status, _, _ = post(port, f"/app/packs/{dirty}/memo", {"memo": "下一版：提高来源上限或补 crm-c 的 seat。"})
        if status != 303:
            raise AssertionError("memo save failed")

        store.save_settings(
            {
                "mode": "byok",
                "base_url": f"http://127.0.0.1:{synthetic.server_port}/v1",
                "model_name": "synthetic-ui-model",
                "timeout_seconds": "5",
                "max_output_tokens": "256",
                "daily_limit": "20",
            },
            api_key="sk-synthetic-ui",
        )
        status, location, body = post(port, f"/app/packs/{dirty}/ai/observe", {})
        if status != 303:
            raise AssertionError(f"observe preview failed: {status} {body[:200]}")
        pending_one = location.rsplit("/", 1)[-1]
        status, location, body = post(port, f"/app/ai/pending/{pending_one}/confirm", {"record_id": dirty})
        if status != 303:
            raise AssertionError(f"observe first step failed: {status} {body[:200]}")
        pending_two = location.rsplit("/", 1)[-1]
        calls_after_first = SyntheticModel.calls
        status, location, _ = post(port, f"/app/ai/pending/{pending_one}/recover", {})
        if status != 303 or location != f"/app/ai/pending/{pending_two}":
            raise AssertionError("completed step did not recover to the same next pending")
        if SyntheticModel.calls != calls_after_first:
            raise AssertionError("recovering a completed step sent another model request")
        recovery = {
            "from_pending": pending_one,
            "to_pending": pending_two,
            "model_calls_before": calls_after_first,
            "model_calls_after": SyntheticModel.calls,
        }

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(device_scale_factor=1, locale="zh-CN")
            capture(page, base, "/", "01-landing-1280.png", out, 1280, manifest)
            capture(page, base, "/app", "02-workbench-1280.png", out, 1280, manifest)
            capture(page, base, "/app/packs/new", "03-new-pack-1280.png", out, 1280, manifest)
            capture(page, base, f"/app/packs/{dirty}", "04-pack-detail-1280.png", out, 1280, manifest)
            capture(page, base, f"/app/packs/{dirty}", "05-pack-detail-768.png", out, 768, manifest)
            capture(page, base, f"/app/packs/{dirty}", "06-pack-detail-390.png", out, 390, manifest)
            capture(page, base, f"/app/packs/{dirty}", "07-pack-detail-360.png", out, 360, manifest)
            capture(page, base, "/app/settings/ai", "08-settings-1280.png", out, 1280, manifest)
            capture(page, base, f"/app/ai/pending/{pending_two}", "09-pending-step-1280.png", out, 1280, manifest)
            capture(page, base, f"/app/ai/pending/{pending_two}", "10-pending-step-390.png", out, 390, manifest)
            status, location, body = post(port, f"/app/ai/pending/{pending_two}/confirm", {"record_id": dirty})
            if status != 303:
                raise AssertionError(f"observe second step failed: {status} {body[:200]}")
            pending_three = location.rsplit("/", 1)[-1]
            status, location, body = post(port, f"/app/ai/pending/{pending_three}/confirm", {"record_id": dirty})
            if status != 303:
                raise AssertionError(f"observe third step failed: {status} {body[:200]}")
            pending_four = location.rsplit("/", 1)[-1]
            status, location, body = post(port, f"/app/ai/pending/{pending_four}/confirm", {"record_id": dirty})
            if status != 303:
                raise AssertionError(f"observe finish failed: {status} {body[:200]}")
            runs["observe"] = location.rsplit("/", 1)[-1]

            status, location, _ = post(port, f"/app/packs/{clean}/ai/observe", {})
            if status != 303:
                raise AssertionError("clean observe preview failed")
            clean_pending_one = location.rsplit("/", 1)[-1]
            status, location, body = post(port, f"/app/ai/pending/{clean_pending_one}/confirm", {"record_id": clean})
            if status != 303:
                raise AssertionError(f"clean observe first step failed: {status} {body[:200]}")
            clean_pending_two = location.rsplit("/", 1)[-1]
            status, location, body = post(port, f"/app/ai/pending/{clean_pending_two}/confirm", {"record_id": clean})
            if status != 303:
                raise AssertionError(f"clean observe second step failed: {status} {body[:200]}")
            clean_pending_three = location.rsplit("/", 1)[-1]
            status, location, body = post(port, f"/app/ai/pending/{clean_pending_three}/confirm", {"record_id": clean})
            if status != 303:
                raise AssertionError(f"clean observe finish failed: {status} {body[:200]}")
            runs["observe_clean"] = location.rsplit("/", 1)[-1]
            dirty_steps = [step["tool"] for step in store.get_run(runs["observe"])["output"]["steps"]]
            clean_steps = [step["tool"] for step in store.get_run(runs["observe_clean"])["output"]["steps"]]
            if dirty_steps != ["list_excluded", "source_detail", "field_policy", "finish"]:
                raise AssertionError(f"unexpected dirty branch: {dirty_steps}")
            if clean_steps != ["list_excluded", "field_policy", "finish"]:
                raise AssertionError(f"unexpected clean branch: {clean_steps}")

            capture(page, base, "/app/ai", "11-ai-audit-1280.png", out, 1280, manifest)
            capture(page, base, f"/app/ai/runs/{runs['observe']}", "12-observe-run-1280.png", out, 1280, manifest)
            capture(page, base, f"/app/ai/runs/{runs['judge']}", "13-judge-run-1280.png", out, 1280, manifest)
            capture(page, base, "/app/packs", "14-packs-list-1280.png", out, 1280, manifest)
            capture(page, base, f"/app/ai/runs/{runs['observe_clean']}", "15-observe-clean-1280.png", out, 1280, manifest)
            capture(page, base, "/app", "16-workbench-390.png", out, 390, manifest)
            capture(page, base, "/app/packs/new", "17-new-pack-390.png", out, 390, manifest)

            page.set_viewport_size({"width": 1280, "height": 900})
            page.goto(base + "/app/packs/new", wait_until="networkidle")
            page.locator('input[name="topic"]').focus()
            page.keyboard.type("键盘录入的 CRM 调查")
            page.locator('input[name="source_limit"]').focus()
            page.keyboard.press("Control+A")
            page.keyboard.type("2")
            page.locator('textarea[name="sources"]').focus()
            page.keyboard.type("crm-k | https://k.example/pricing | K CRM | 键盘输入 | 5 | price=10;seat=1")
            page.locator('input[name="topic"]').focus()
            keyboard_target = out / "18-keyboard-form-1280.png"
            page.screenshot(path=str(keyboard_target), full_page=True)
            keyboard_data = keyboard_target.read_bytes()
            keyboard_width, keyboard_height = png_size(keyboard_data)
            manifest.append(
                {
                    "file": keyboard_target.name,
                    "path": "/app/packs/new",
                    "viewport": "1280x900",
                    "pixels": f"{keyboard_width}x{keyboard_height}",
                    "bytes": len(keyboard_data),
                    "sha256": hashlib.sha256(keyboard_data).hexdigest(),
                    "keyboard_focus": True,
                }
            )
            page.locator('button[type="submit"]').focus()
            page.keyboard.press("Enter")
            page.wait_for_url(re.compile(r"/app/packs/[a-f0-9]{12}$"), timeout=15000)
            keyboard_run = page.url.rsplit("/", 1)[-1]
            capture(page, base, f"/app/packs/{keyboard_run}", "19-keyboard-created-1280.png", out, 1280, manifest)
            capture(
                page,
                base,
                f"/app/packs/{dirty}/export?inline=1",
                "20-export-390.png",
                out,
                390,
                manifest,
                check_overflow=False,
            )

            status, location, body = post(port, f"/app/packs/{dirty}/ai/judge", {})
            if status != 303:
                raise AssertionError(f"drift preview failed: {status} {body[:200]}")
            drift_pending = location.rsplit("/", 1)[-1]
            capture(page, base, f"/app/ai/pending/{drift_pending}", "21-pending-frozen-target-1280.png", out, 1280, manifest)
            calls_before_drift = SyntheticModel.calls
            status, _, body = post(
                port,
                "/app/settings/ai",
                {
                    "mode": "byok",
                    "base_url": f"http://127.0.0.1:{synthetic.server_port}/v1",
                    "model_name": "synthetic-drift-model",
                    "timeout_seconds": "5",
                    "max_output_tokens": "256",
                    "daily_limit": "20",
                },
            )
            if status != 200:
                raise AssertionError(f"drift settings change failed: {status} {body[:200]}")
            status, _, body = post(port, f"/app/ai/pending/{drift_pending}/confirm", {"record_id": dirty})
            if status != 409:
                raise AssertionError(f"drift confirmation was not blocked: {status} {body[:200]}")
            if SyntheticModel.calls != calls_before_drift:
                raise AssertionError("drift-blocked confirmation sent a model request")
            drift_record = store.get_pending(drift_pending)
            if not drift_record or drift_record["status"] != "error":
                raise AssertionError("drift confirmation did not become an error state")
            capture(page, base, f"/app/ai/pending/{drift_pending}", "22-drift-blocked-1280.png", out, 1280, manifest)
            capture(page, base, f"/app/packs/{dirty}/evidence/crm-a", "23-evidence-fetched-1280.png", out, 1280, manifest)
            capture(page, base, f"/app/packs/{dirty}/evidence/crm-d", "24-evidence-blocked-1280.png", out, 1280, manifest)
            capture(page, base, f"/app/packs/{dirty}", "25-pack-detail-fetched-390.png", out, 390, manifest)
            browser.close()

        status, data = get(port, f"/app/packs/{dirty}/export")
        if status != 200:
            raise AssertionError("export failed")
        export = out / "browser-scout-export.json"
        export.write_bytes(data)
        exported = json.loads(data)
        if "sk-" in data.decode("utf-8", errors="ignore"):
            raise AssertionError("export leaked a key-like string")
        manifest.append(
            {
                "file": export.name,
                "path": f"/app/packs/{dirty}/export",
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "record_id": dirty,
                "record_version": exported["exported_record"]["version"],
            }
        )
        report = {
            "product": "Browser Scout",
            "version": __version__,
            "record_id": dirty,
            "clean_record_id": clean,
            "keyboard_record_id": keyboard_run,
            "runs": runs,
            "recovery": recovery,
            "observe_branches": {
                "excluded": {"tools": dirty_steps, "run_id": runs["observe"]},
                "clean": {"tools": clean_steps, "run_id": runs["observe_clean"]},
            },
            "fetch_evidence": {
                "record_id": dirty,
                "allowed_origins": fetched_record["result"]["allowed_origins"],
                "summary": fetch_summary,
                "source_requests": SourcePage.requests,
                "sources": {
                    key: {
                        "status": value["status"],
                        "requested_url": value["requested_url"],
                        "final_url": value["final_url"],
                        "http_status": value["http_status"],
                        "fetched_at": value["fetched_at"],
                        "bytes": value["bytes"],
                        "sha256": value["sha256"],
                        "excerpt": value["excerpt"],
                        "error": value["error"],
                    }
                    for key, value in fetched_sources.items()
                },
            },
            "files": manifest,
            "source_scope": "all_scout_records",
            "ui_list_limit": 500,
            "synthetic_model_sent": True,
            "synthetic_model_calls": SyntheticModel.calls,
            "synthetic_http_targets": SyntheticModel.requests,
            "drift_blocked": {
                "pending_id": drift_pending,
                "http_status": 409,
                "pending_status": drift_record["status"],
                "model_calls_before": calls_before_drift,
                "model_calls_after": SyntheticModel.calls,
            },
            "real_model_sent": False,
            "identity_authenticated": False,
            "screen_reader_tested": False,
            "wcag_full_audit": False,
            "horizontal_overflow": False,
            "key_leak": False,
        }
        (out / "manifest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"files": len(manifest), "record_id": dirty}, ensure_ascii=False))
    finally:
        httpd.shutdown()
        httpd.server_close()
        synthetic.shutdown()
        synthetic.server_close()
        source_site.shutdown()
        source_site.server_close()
        outside_site.shutdown()
        outside_site.server_close()
        server.STORE = None
        tmp.cleanup()


if __name__ == "__main__":
    main()
