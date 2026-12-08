"""Source-bound web research: choose a limited source set, keep provenance and gaps."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any
from urllib.parse import urlparse

from app import fetcher

TITLE = "Browser Scout"
TAGLINE = "先由模型从候选中选定正式来源并说明舍弃理由，再读取批准页面，把 URL、取舍、缺失字段和原文证据留在同一条记录里。"
VERSION = "0.3.0"
KIND = "scout_report"
CORE_CAPABILITY = "judge"

STATUS_LABEL = {
    "awaiting_model": "待模型选源",
    "routed": "已模型选源",
    "collected": "已收拢",
    "rescouted": "已重收拢",
    "needs_review": "待核对",
}

FIELDS = [
    {
        "name": "topic",
        "label": "调查主题",
        "type": "text",
        "required": True,
        "placeholder": "三家 CRM 的价格与坐席",
    },
    {
        "name": "source_limit",
        "label": "来源上限",
        "type": "number",
        "required": True,
        "placeholder": "2",
    },
    {
        "name": "fields",
        "label": "比较字段（逗号分隔）",
        "type": "text",
        "required": True,
        "placeholder": "price,seat",
    },
    {
        "name": "sources",
        "label": "来源（每行：id | URL | 标题 | 摘要 | 优先级1-5 | key=value;key=value）",
        "type": "textarea",
        "required": True,
        "placeholder": "crm-a | https://a.example/pricing | A CRM | 官方定价页 | 5 | price=99;seat=5\ncrm-b | https://b.example/pricing | B CRM | 官方定价页 | 4 | price=120",
    },
    {
        "name": "allow_origins",
        "label": "批准读取的站点（可选，逗号或换行分隔）",
        "type": "text",
        "required": False,
        "placeholder": "https://a.example, https://b.example",
    },
]
ACTIONS = [{"value": "rescout", "label": "按新上限重收拢"}]
CAPABILITIES = [
    {"key": "judge", "label": "判断 / 选源", "hint": "由模型从候选中选定正式采用来源，并逐条说明舍弃理由"},
    {"key": "explain", "label": "解释", "hint": "用 URL 与缺失字段解释模型选定与舍弃的来源"},
    {"key": "generate", "label": "生成", "hint": "生成带 URL 出处的 Markdown 比较表与补证清单"},
    {"key": "observe", "label": "观察", "hint": "按工具实际结果逐步核对舍弃来源与字段规则"},
]

_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_FIELD = re.compile(r"^[\w\u4e00-\u9fff-]{1,40}$", re.UNICODE)
_MAX_SOURCES = 200
_MAX_FIELDS = 12
_MAX_LIMIT = 50
_MAX_TEXT = 300
_MAX_SNIPPET = 2_000
_MAX_URL = 500
_MAX_ATTRS = 20


def digest(value: Any) -> str:
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _text(value: Any, label: str, limit: int) -> str:
    text = str(value or "").strip()
    if not 1 <= len(text) <= limit:
        raise ValueError(f"{label}必须在 1 到 {limit} 个字符之间")
    return text


def _int(value: Any, label: str, low: int, high: int) -> int:
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}必须是整数") from exc
    if not low <= parsed <= high:
        raise ValueError(f"{label}必须在 {low} 到 {high} 之间")
    return parsed


def _source_id(value: Any) -> str:
    text = str(value or "").strip()
    if not _ID.match(text):
        raise ValueError("来源 ID 只能使用字母、数字、下划线或短横线")
    return text


def _url(value: Any) -> str:
    text = _text(value, "来源 URL", _MAX_URL)
    parsed = urlparse(text)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("来源 URL 必须是 http 或 https 地址")
    return text


def _fields(raw: Any) -> list[str]:
    fields: list[str] = []
    seen: set[str] = set()
    for part in str(raw or "").split(","):
        name = part.strip()
        if not name:
            continue
        if not _FIELD.match(name):
            raise ValueError(f"字段名不合法：{name}")
        if name in seen:
            raise ValueError(f"字段重复：{name}")
        seen.add(name)
        fields.append(name)
    if not fields:
        raise ValueError("至少需要一个比较字段")
    if len(fields) > _MAX_FIELDS:
        raise ValueError(f"比较字段不能超过 {_MAX_FIELDS} 个")
    return fields


def _attrs(raw: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    if not raw.strip():
        return attrs
    for pair in raw.split(";"):
        if not pair.strip():
            continue
        if "=" not in pair:
            raise ValueError("来源属性必须是 key=value 形式")
        key, value = pair.split("=", 1)
        key, value = key.strip(), value.strip()
        if not key or len(key) > 40 or len(value) > _MAX_TEXT:
            raise ValueError("来源属性的 key 或 value 超出长度限制")
        if key in attrs:
            raise ValueError(f"来源属性重复：{key}")
        attrs[key] = value
    if len(attrs) > _MAX_ATTRS:
        raise ValueError(f"来源属性不能超过 {_MAX_ATTRS} 个")
    return attrs


def _sources(raw: Any, fields: list[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, line in enumerate(str(raw or "").splitlines(), start=1):
        if not line.strip():
            continue
        parts = [part.strip() for part in line.split("|")]
        if len(parts) == 4:
            source_id = f"s{index}"
            url, title, snippet, raw_attrs = parts
            priority = 3
        elif len(parts) == 6:
            source_id, url, title, snippet, raw_priority, raw_attrs = parts
            priority = _int(raw_priority, "来源优先级", 1, 5)
        else:
            raise ValueError("来源格式必须是 id | URL | 标题 | 摘要 | 优先级 | 属性，兼容 URL | 标题 | 摘要 | 属性")
        source_id = _source_id(source_id)
        if source_id in seen:
            raise ValueError(f"来源 ID 重复：{source_id}")
        seen.add(source_id)
        url = _url(url)
        attrs = _attrs(raw_attrs)
        missing = [field for field in fields if field not in attrs]
        rows.append(
            {
                "id": source_id,
                "url": url,
                "title": _text(title, "来源标题", _MAX_TEXT),
                "snippet": _text(snippet, "来源摘要", _MAX_SNIPPET),
                "priority": priority,
                "attrs": attrs,
                "domain": urlparse(url).netloc,
                "missing": missing,
            }
        )
    if not rows:
        raise ValueError("至少需要一个来源")
    if len(rows) > _MAX_SOURCES:
        raise ValueError(f"来源不能超过 {_MAX_SOURCES} 条")
    return rows


def _origins(raw: Any, sources: list[dict[str, Any]]) -> list[str]:
    explicit = [part.strip() for part in re.split(r"[,\n]", str(raw or "")) if part.strip()]
    values = explicit or [str(item["url"]) for item in sources]
    if len(values) > 200:
        raise ValueError("批准读取的站点不能超过 200 个")
    try:
        return fetcher.normalize_origins(values)
    except ValueError as exc:
        raise ValueError(f"批准读取的站点不合法：{exc}") from exc


def _fetch_of(source: dict[str, Any]) -> dict[str, Any]:
    fetch = source.get("fetch")
    return fetch if isinstance(fetch, dict) else {"status": "manual", "label": fetcher.STATUS_LABEL["manual"]}


def _fetch_counts(sources: list[dict[str, Any]]) -> dict[str, int]:
    return fetcher.summarize(_fetch_of(item) for item in sources)


def _with_completeness(source: dict[str, Any], field_count: int) -> dict[str, Any]:
    item = dict(source)
    item["completeness"] = round((field_count - len(item["missing"])) / field_count, 4) if field_count else 0.0
    return item


def _ranked(sources: list[dict[str, Any]], field_count: int) -> list[dict[str, Any]]:
    """Stable fact index for model routing; the order is not a formal decision."""
    return sorted(
        [_with_completeness(item, field_count) for item in sources],
        key=lambda item: (-int(item["priority"]), len(item["missing"]), str(item["id"])),
    )


def _select(sources: list[dict[str, Any]], limit: int, field_count: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ranked = _ranked(sources, field_count)
    selected = ranked[:limit]
    excluded = [{**item, "reason": "超出上限"} for item in ranked[limit:]]
    return selected, excluded


def _checks(
    selected: list[dict[str, Any]],
    limit: int,
    missing_count: int,
    allowed_origins: list[str],
    fetch_pool: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    count = len(selected)
    statuses = _fetch_counts(fetch_pool if fetch_pool is not None else selected)
    fetched = statuses.get("fetched", 0)
    manual = statuses.get("manual", 0)
    total = len(fetch_pool) if fetch_pool is not None else count
    problems = sum(statuses.get(key, 0) for key in ("failed", "blocked", "unsupported", "too_large", "timeout", "skipped"))
    return [
        {"key": "limit", "label": "来源未超上限", "ok": count <= limit, "detail": f"{count}/{limit} 条"},
        {"key": "coverage", "label": "至少采用一条来源", "ok": bool(selected), "detail": f"{count} 条采用"},
        {
            "key": "provenance",
            "label": "采用来源均有 URL",
            "ok": all(str(item.get("url", "")).startswith(("http://", "https://")) for item in selected),
            "detail": f"{count} 条带 URL",
        },
        {
            "key": "missing",
            "label": "缺失字段已标出",
            "ok": True,
            "detail": f"{missing_count} 个缺失字段" if missing_count else "字段完整",
        },
        {
            "key": "fetch",
            "label": "全部来源已读取或标为手工",
            "ok": fetched + manual == total and not problems,
            "detail": f"{fetched} 条已读取 / {manual} 条手工 / {problems} 条异常；批准站点 {len(allowed_origins)} 个",
        },
    ]


def _result(
    topic: str,
    fields: list[str],
    limit: int,
    selected: list[dict[str, Any]],
    excluded: list[dict[str, Any]],
    allowed_origins: list[str] | None = None,
) -> dict[str, Any]:
    count = len(selected)
    missing_count = sum(len(item["missing"]) for item in selected)
    allowed_origins = list(allowed_origins or [])
    return {
        "topic": topic,
        "fields": fields,
        "limit": limit,
        "selected": selected,
        "excluded": excluded,
        "selected_count": count,
        "remaining": max(0, limit - count),
        "utilization": round(count / limit, 4) if limit else 0.0,
        "missing_count": missing_count,
        "status": "collected",
        "summary": f"{topic}: 采用 {count}/{limit} 条来源，{missing_count} 个缺失字段",
        "checks": _checks(selected, limit, missing_count, allowed_origins, [*selected, *excluded]),
        "allowed_origins": allowed_origins,
        "fetch_summary": _fetch_counts([*selected, *excluded]),
        "resolution": {},
        "memo": "",
        "markdown": "",
    }


def _draft_result(
    topic: str,
    fields: list[str],
    limit: int,
    candidates: list[dict[str, Any]],
    allowed_origins: list[str] | None = None,
) -> dict[str, Any]:
    allowed_origins = list(allowed_origins or [])
    missing_count = sum(len(item.get("missing", [])) for item in candidates)
    return {
        "topic": topic,
        "fields": fields,
        "limit": limit,
        "candidates": candidates,
        "selected": [],
        "excluded": [],
        "selected_count": 0,
        "remaining": limit,
        "utilization": 0.0,
        "missing_count": missing_count,
        "status": "awaiting_model",
        "summary": f"{topic}: 待模型从 {len(candidates)} 条候选中选定正式采用来源（上限 {limit} 条）",
        "checks": _checks([], limit, missing_count, allowed_origins, candidates),
        "allowed_origins": allowed_origins,
        "fetch_summary": _fetch_counts(candidates),
        "resolution": {},
        "memo": "",
        "markdown": "",
        "model_routed": False,
        "route_summary": "",
        "route_verdict": "",
        "route_risk": "",
        "route_confidence": 0.0,
        "route_findings": [],
        "route_digest": "",
        "route_run_id": "",
    }


def create(payload: dict[str, Any], existing: Any = None) -> dict[str, Any]:
    del existing
    topic = _text(payload.get("topic", ""), "调查主题", 120)
    limit = _int(payload.get("source_limit", payload.get("budget_tokens", 0)), "来源上限", 1, _MAX_LIMIT)
    fields = _fields(payload.get("fields", ""))
    sources = _sources(payload.get("sources", ""), fields)
    allowed_origins = _origins(payload.get("allow_origins", ""), sources)
    candidates = _ranked(sources, len(fields))
    return _draft_result(topic, fields, limit, candidates, allowed_origins)


def _candidate_index(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    candidates = result.get("candidates")
    if isinstance(candidates, list) and candidates:
        return {str(item["id"]): item for item in candidates if isinstance(item, dict) and item.get("id")}
    rows = [*result.get("selected", []), *result.get("excluded", [])]
    return {str(item["id"]): item for item in rows if isinstance(item, dict) and item.get("id")}


def _plan_route(result: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("模型选源结果必须是对象")
    index = _candidate_index(result)
    if not index:
        raise ValueError("当前记录没有可路由候选")
    limit = int(result.get("limit", 0))
    if limit < 1:
        raise ValueError("来源上限非法")

    verdict = str(payload.get("verdict", "")).strip()
    if verdict not in {"usable", "needs_review", "blocked"}:
        raise ValueError("模型 verdict 必须是 usable、needs_review 或 blocked")
    risk = str(payload.get("risk", "")).strip()
    if risk not in {"low", "medium", "high"}:
        raise ValueError("模型 risk 必须是 low、medium 或 high")
    try:
        confidence = float(payload.get("confidence", 0))
    except (TypeError, ValueError) as exc:
        raise ValueError("模型 confidence 必须是数字") from exc
    if not 0 <= confidence <= 1:
        raise ValueError("模型 confidence 必须在 0 到 1 之间")
    summary = _text(payload.get("summary", ""), "模型选源摘要", 500)

    raw_selected = payload.get("selected")
    if not isinstance(raw_selected, list):
        raise ValueError("模型 selected 必须是来源 ID 数组")
    selected_ids: list[str] = []
    for value in raw_selected:
        source_id = str(value or "").strip()
        if not source_id or source_id not in index:
            raise ValueError(f"模型选择了不存在的候选来源：{source_id or '(空)'}")
        if source_id in selected_ids:
            raise ValueError(f"模型重复选择来源：{source_id}")
        selected_ids.append(source_id)
    if len(selected_ids) > limit:
        raise ValueError(f"模型选择 {len(selected_ids)} 条，超过来源上限 {limit}")

    raw_excluded = payload.get("excluded")
    if not isinstance(raw_excluded, list):
        raise ValueError("模型 excluded 必须是对象数组")
    excluded_rows: list[dict[str, Any]] = []
    excluded_ids: list[str] = []
    for item in raw_excluded:
        if not isinstance(item, dict):
            raise ValueError("excluded 的每一项必须是对象")
        source_id = str(item.get("source_id") or item.get("id") or "").strip()
        if not source_id or source_id not in index:
            raise ValueError(f"模型舍弃了不存在的候选来源：{source_id or '(空)'}")
        if source_id in excluded_ids:
            raise ValueError(f"模型重复舍弃来源：{source_id}")
        reason = str(item.get("reason", "")).strip()
        if not reason or len(reason) > 300:
            raise ValueError(f"舍弃来源 {source_id} 必须给出 1 到 300 字理由")
        excluded_ids.append(source_id)
        source = index[source_id]
        excluded_rows.append({**source, "reason": reason})

    overlap = set(selected_ids) & set(excluded_ids)
    if overlap:
        raise ValueError(f"来源不能同时采用和舍弃：{'、'.join(sorted(overlap))}")
    covered = set(selected_ids) | set(excluded_ids)
    if covered != set(index):
        missing = sorted(set(index) - covered)
        extra = sorted(covered - set(index))
        detail = "、".join([*missing, *extra])
        raise ValueError(f"模型必须覆盖全部候选来源，未覆盖或越界：{detail}")
    if not selected_ids and verdict == "usable":
        raise ValueError("没有采用任何来源时 verdict 不能是 usable")

    selected_rows = [index[source_id] for source_id in selected_ids]
    missing_count = sum(len(item.get("missing", [])) for item in selected_rows)
    route_summary = f"{result.get('topic', '来源调查')}: 模型采用 {len(selected_rows)}/{limit} 条，舍弃 {len(excluded_rows)} 条；{summary}"
    status = "routed" if selected_rows and verdict != "blocked" else "needs_review"
    findings = payload.get("findings", [])
    if not isinstance(findings, list):
        raise ValueError("模型 findings 必须是数组")
    clean_findings: list[dict[str, str]] = []
    for item in findings:
        if not isinstance(item, dict):
            raise ValueError("findings 的每一项必须是对象")
        finding = str(item.get("finding", "")).strip()
        if not finding:
            continue
        clean_findings.append({"source_id": str(item.get("source_id", "")).strip(), "finding": finding[:300]})
    route_digest = digest(
        {
            "selected": selected_ids,
            "excluded": [{"source_id": item["id"], "reason": item["reason"]} for item in excluded_rows],
            "verdict": verdict,
            "risk": risk,
            "confidence": confidence,
            "summary": summary,
        }
    )
    return {
        "selected": selected_rows,
        "excluded": excluded_rows,
        "selected_ids": selected_ids,
        "excluded_ids": excluded_ids,
        "selected_count": len(selected_rows),
        "missing_count": missing_count,
        "status": status,
        "verdict": verdict,
        "risk": risk,
        "confidence": confidence,
        "summary": summary,
        "route_summary": route_summary[:500],
        "findings": clean_findings,
        "route_digest": route_digest,
    }


def route_output(plan: dict[str, Any]) -> dict[str, Any]:
    return {
        "title": "模型选源结果",
        "verdict": plan["verdict"],
        "risk": plan["risk"],
        "confidence": plan["confidence"],
        "summary": plan["summary"],
        "selected": plan["selected_ids"],
        "excluded": [{"source_id": item["id"], "reason": item["reason"]} for item in plan["excluded"]],
        "findings": plan["findings"],
        "route_digest": plan["route_digest"],
    }


def apply_route(result: dict[str, Any], plan: dict[str, Any], run_id: str) -> dict[str, Any]:
    updated = copy.deepcopy(result)
    updated["selected"] = copy.deepcopy(plan["selected"])
    updated["excluded"] = copy.deepcopy(plan["excluded"])
    updated["selected_count"] = plan["selected_count"]
    updated["remaining"] = max(0, int(updated.get("limit", 0)) - plan["selected_count"])
    updated["utilization"] = round(plan["selected_count"] / int(updated["limit"]), 4) if int(updated["limit"]) else 0.0
    updated["missing_count"] = plan["missing_count"]
    updated["status"] = plan["status"]
    updated["summary"] = plan["route_summary"]
    updated["checks"] = _checks(
        updated["selected"],
        int(updated["limit"]),
        plan["missing_count"],
        updated.get("allowed_origins", []),
        updated.get("candidates", []),
    )
    updated["fetch_summary"] = _fetch_counts(updated.get("candidates", []))
    updated["model_routed"] = True
    updated["route_summary"] = plan["summary"]
    updated["route_verdict"] = plan["verdict"]
    updated["route_risk"] = plan["risk"]
    updated["route_confidence"] = plan["confidence"]
    updated["route_findings"] = plan["findings"]
    updated["route_digest"] = plan["route_digest"]
    updated["route_run_id"] = run_id
    return updated


def act(record: dict[str, Any], action: str, form: dict[str, Any]) -> dict[str, Any]:
    if action != "rescout":
        raise ValueError("未知操作")
    result = record["result"]
    if not result.get("model_routed"):
        raise ValueError("请先完成模型选源，再调整来源上限")
    raw_limit = form.get("source_limit", form.get("note", result.get("limit", 0)))
    limit = _int(raw_limit, "来源上限", 1, _MAX_LIMIT)
    fields = list(result.get("fields", []))
    candidates = list(_candidate_index(result).values())
    updated = _draft_result(
        str(result.get("topic", "")),
        fields,
        limit,
        candidates,
        result.get("allowed_origins", []),
    )
    updated["memo"] = result.get("memo", "")
    updated["summary"] = f"{updated['summary']}（上限已更新，重新等待模型选源）"
    return updated


def save_memo(record: dict[str, Any], form: dict[str, Any]) -> dict[str, Any]:
    result = record["result"]
    if not result.get("model_routed"):
        raise ValueError("请先完成模型选源，再保存备注")
    memo = str(form.get("memo", "")).strip()
    if len(memo) > 500:
        raise ValueError("备注不能超过 500 个字符")
    updated = dict(result)
    updated["memo"] = memo
    return updated


def fetch_sources(record: dict[str, Any], *, timeout: float = 4.0, max_sources: int = 20) -> dict[str, Any]:
    """Read every source URL inside the record's approved origins.

    Each source keeps its own status, final URL, timestamp, hash and excerpt.
    Manual input is preserved but never presented as a page read.
    """
    result = record["result"]
    if not result.get("model_routed"):
        raise ValueError("请先完成模型选源，再读取批准来源")
    result = copy.deepcopy(result)
    origins = list(result.get("allowed_origins") or [])
    targets = [*result.get("selected", []), *result.get("excluded", [])]
    for index, source in enumerate(targets):
        if index >= max_sources:
            source["fetch"] = {
                "status": "skipped",
                "label": "本次未读取",
                "requested_url": source.get("url", ""),
                "final_url": source.get("url", ""),
                "fetched_at": "",
                "http_status": 0,
                "content_type": "",
                "bytes": 0,
                "sha256": "",
                "title": "",
                "excerpt": "",
                "error": f"单次最多读取 {max_sources} 条，其余保留手工状态",
                "redirects": 0,
            }
            continue
        try:
            source["fetch"] = fetcher.fetch(source["url"], origins, timeout=timeout)
        except Exception as exc:
            source["fetch"] = {
                "status": "failed",
                "label": fetcher.STATUS_LABEL["failed"],
                "requested_url": source.get("url", ""),
                "final_url": source.get("url", ""),
                "fetched_at": "",
                "http_status": 0,
                "content_type": "",
                "bytes": 0,
                "sha256": "",
                "title": "",
                "excerpt": "",
                "error": str(exc)[:240],
                "redirects": 0,
            }
    result["fetch_summary"] = _fetch_counts(targets)
    result["checks"] = _checks(
        result.get("selected", []),
        int(result.get("limit", 1)),
        int(result.get("missing_count", 0)),
        origins,
        targets,
    )
    problems = sum(result["fetch_summary"].get(key, 0) for key in ("failed", "blocked", "unsupported", "too_large", "timeout"))
    fetched = result["fetch_summary"].get("fetched", 0)
    if problems:
        result["status"] = "needs_review"
    result["summary"] = (
        f"{result.get('topic', '')}: 采用 {result.get('selected_count')}/{result.get('limit')} 条来源，"
        f"已读取 {fetched} 条，异常 {problems} 条，{result.get('missing_count', 0)} 个缺失字段"
    )
    return result


def find_source(result: dict[str, Any], source_id: str) -> dict[str, Any] | None:
    for item in [*result.get("selected", []), *result.get("excluded", [])]:
        if item.get("id") == source_id:
            return item
    return None


def snapshot(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "topic": result.get("topic"),
        "fields": result.get("fields", []),
        "limit": result.get("limit"),
        "candidates": result.get("candidates", []),
        "selected": result.get("selected", []),
        "excluded": result.get("excluded", []),
        "selected_count": result.get("selected_count"),
        "remaining": result.get("remaining"),
        "utilization": result.get("utilization"),
        "missing_count": result.get("missing_count"),
        "status": result.get("status"),
        "checks": result.get("checks", []),
        "allowed_origins": result.get("allowed_origins", []),
        "fetch_summary": result.get("fetch_summary", {}),
        "resolution": result.get("resolution", {}),
        "memo": result.get("memo", ""),
        "markdown": result.get("markdown", ""),
        "model_routed": bool(result.get("model_routed", False)),
        "route_summary": result.get("route_summary", ""),
        "route_verdict": result.get("route_verdict", ""),
        "route_risk": result.get("route_risk", ""),
        "route_confidence": result.get("route_confidence", 0.0),
        "route_findings": result.get("route_findings", []),
        "route_digest": result.get("route_digest", ""),
        "route_run_id": result.get("route_run_id", ""),
    }


def scout_overview(records: list[dict[str, Any]]) -> dict[str, Any]:
    items = [item for item in records if item.get("kind", KIND) == KIND]
    utilizations = [float(item.get("result", {}).get("utilization") or 0) for item in items]
    statuses: dict[str, int] = {}
    for item in items:
        status = str(item.get("result", {}).get("status", "collected"))
        statuses[status] = statuses.get(status, 0) + 1
    return {
        "total": len(items),
        "statuses": statuses,
        "average_utilization": round(sum(utilizations) / len(utilizations), 4) if utilizations else 0.0,
        "recent": [
            {
                "id": item["id"],
                "topic": item.get("result", {}).get("topic"),
                "status": item.get("result", {}).get("status"),
                "selected_count": item.get("result", {}).get("selected_count"),
                "limit": item.get("result", {}).get("limit"),
            }
            for item in sorted(items, key=lambda value: str(value.get("created_at", "")), reverse=True)[:5]
        ],
    }


def _source_mark(source: dict[str, Any]) -> str:
    fetch = _fetch_of(source)
    status = str(fetch.get("status", "manual"))
    if status == "fetched":
        return "已读取"
    if status == "manual":
        return "手工"
    return str(fetch.get("label") or status)


def _table(result: dict[str, Any]) -> str:
    fields = result.get("fields", [])
    header = "| 来源 | " + " | ".join(fields) + " |"
    sep = "| --- | " + " | ".join("---" for _ in fields) + " |"
    rows = []
    for source in result.get("selected", []):
        rows.append(
            f"| [{source['title']}（{_source_mark(source)}）]({source['url']}) | "
            + " | ".join(source["attrs"].get(field, "缺失") for field in fields)
            + " |"
        )
    return "\n".join([header, sep, *rows])


def _evidence_lines(result: dict[str, Any]) -> list[str]:
    lines = ["## 可回查来源证据"]
    for source in [*result.get("selected", []), *result.get("excluded", [])]:
        fetch = _fetch_of(source)
        status = str(fetch.get("status", "manual"))
        if status == "fetched":
            lines.append(
                f"- {source['id']} · 已读取 · {fetch.get('final_url') or source['url']} · "
                f"{fetch.get('fetched_at')} · HTTP {fetch.get('http_status')} · SHA-256 {str(fetch.get('sha256', ''))[:16]}… · "
                f"片段「{fetch.get('excerpt', '')}」"
            )
        elif status == "manual":
            lines.append(f"- {source['id']} · 手工录入 · 未读取网页 · {source['url']}")
        else:
            lines.append(
                f"- {source['id']} · {fetch.get('label', status)} · {fetch.get('final_url') or source['url']} · "
                f"{fetch.get('error', '')}"
            )
    return lines


def local_output(capability: str, record: dict[str, Any], records: list[dict[str, Any]]) -> dict[str, Any]:
    result = record["result"]
    selected = result.get("selected", [])
    excluded = result.get("excluded", [])
    overview = scout_overview(records)
    high_excluded = [item for item in excluded if int(item.get("priority", 0)) >= 4]
    missing = sorted({field for item in selected for field in item.get("missing", [])})
    fetch_statuses = [_fetch_of(item).get("status", "manual") for item in selected]
    fetch_problems = [item for item in selected if _fetch_of(item).get("status") in {"failed", "blocked", "unsupported", "too_large", "timeout", "skipped"}]
    manual = [item for item in selected if _fetch_of(item).get("status") == "manual"]
    if capability == "judge":
        if not selected:
            verdict, risk = "blocked", "high"
        elif high_excluded or missing or fetch_problems:
            verdict, risk = "needs_review", "medium"
        else:
            verdict, risk = "usable", "low"
        findings = [
            {"source_id": item["id"], "finding": f"优先级 {item['priority']} 的来源因上限被舍弃"}
            for item in high_excluded[:5]
        ]
        if missing:
            findings.append({"source_id": record["id"], "finding": f"采用来源缺少字段：{'、'.join(missing[:8])}"})
        if fetch_problems:
            findings.append(
                {
                    "source_id": record["id"],
                    "finding": f"{len(fetch_problems)} 条采用来源读取异常：" + "、".join(
                        f"{item['id']}（{_fetch_of(item).get('label', '异常')}）" for item in fetch_problems[:5]
                    ),
                }
            )
        if manual:
            findings.append(
                {
                    "source_id": record["id"],
                    "finding": f"{len(manual)} 条采用来源仍是手工录入：{'、'.join(item['id'] for item in manual[:8])}；比较表会标注“手工”",
                }
            )
        return {
            "verdict": verdict,
            "risk": risk,
            "confidence": 0.86,
            "findings": findings,
            "missing": missing,
            "fetch": fetcher.summarize(_fetch_of(item) for item in selected),
            "next_action": "先核对读取异常与被舍弃的高优先级来源，再决定重试、补证或提高来源上限",
        }
    if capability == "explain":
        body = (
            f"当前调查共 {overview['total']} 条记录，本记录上限 {result.get('limit')} 条，"
            f"采用 {len(selected)} 条，舍弃 {len(excluded)} 条，缺失字段 {result.get('missing_count', 0)} 个。"
        )
        if selected:
            body += " 采用：" + "、".join(
                f"{item['title']}（{item['domain']}，优先级 {item['priority']}，{_source_mark(item)}）" for item in selected[:8]
            ) + "。"
        if excluded:
            body += " 舍弃：" + "、".join(f"{item['title']}（{item.get('reason', '超出上限')}）" for item in excluded[:8]) + "。"
        if missing:
            body += " 仍缺：" + "、".join(missing[:8]) + "。"
        if fetch_statuses.count("fetched"):
            body += f" 已读取 {fetch_statuses.count('fetched')} 条批准页面，证据片段和 SHA-256 在导出与详情页可回查。"
        return {
            "title": "这版来源范围为什么这样定",
            "body": body,
            "citations": [
                f"{item['url']}#sha256={_fetch_of(item).get('sha256', '')}"
                if _fetch_of(item).get("status") == "fetched"
                else item["url"]
                for item in selected[:12]
            ],
            "uncertainties": [
                "网页片段只代表读取当时的内容，未做全文语义校验",
                *([f"{len(manual)} 条采用来源仍是手工录入，未读取网页"] if manual else []),
                *([f"{len(fetch_problems)} 条采用来源读取异常，比较表已显式标注"] if fetch_problems else []),
            ],
        }
    if capability == "generate":
        markdown = _table(result) + "\n\n" + "\n".join(_evidence_lines(result))
        suggestions = [
            {"source_id": item["id"], "suggestion": f"补 {item['domain']} 的 {'、'.join(item['missing'])}，或把它降为舍弃"}
            for item in selected
            if item.get("missing")
        ]
        if high_excluded:
            suggestions.extend(
                {"source_id": item["id"], "suggestion": f"若必须保留 {item['title']}，提高来源上限或替换低优先级来源"}
                for item in high_excluded[:5]
            )
        if fetch_problems:
            suggestions.extend(
                {"source_id": item["id"], "suggestion": f"重试 {item['url']}：{_fetch_of(item).get('error', '读取异常')}"}
                for item in fetch_problems[:5]
            )
        if not suggestions:
            suggestions.append({"source_id": record["id"], "suggestion": "当前来源范围已覆盖高优先级来源；可继续补充字段或导出比较表"})
        lines = [f"# {result.get('topic', '来源调查')} 的比较表", "", markdown, "", "## 补证清单"]
        for suggestion in suggestions:
            lines.append(f"- [{suggestion['source_id']}] {suggestion['suggestion']}")
        return {
            "title": "来源比较表与补证清单",
            "body": "\n".join(lines),
            "markdown": markdown,
            "suggestions": suggestions,
            "editable": True,
        }
    raise ValueError("未知模型能力")


TOOL_SPECS = [
    {"name": "list_excluded", "description": "列出模型正式选源时舍弃的当前调查来源", "args": {}},
    {"name": "source_detail", "description": "读取一条来源的 URL、标题、优先级、属性、缺失字段与采用状态", "args": {"id": "string"}},
    {"name": "field_policy", "description": "读取来源上限、优先级、URL 与缺失字段规则", "args": {}},
    {"name": "finish", "description": "结束观察并给出结论", "args": {}},
]


def _all_sources(result: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for entry in result.get("selected", []):
        rows.append({**entry, "selected": True})
    for entry in result.get("excluded", []):
        rows.append({**entry, "selected": False})
    return rows


def run_tool(record: dict[str, Any], tool: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    args = args or {}
    result = record["result"]
    if tool == "list_excluded":
        return {"tool": tool, "count": len(result.get("excluded", [])), "excluded": result.get("excluded", [])}
    if tool == "source_detail":
        source_id = str(args.get("id", "")).strip()
        if not source_id:
            raise ValueError("source_detail 需要来源 ID")
        item = next((entry for entry in _all_sources(result) if entry.get("id") == source_id), None)
        if not item:
            raise ValueError(f"来源不存在：{source_id}")
        return {"tool": tool, "source": item}
    if tool == "field_policy":
        return {
            "tool": tool,
            "rules": [
                "正式采用来源只能由模型从候选中选定，规则只建立事实索引和硬校验",
                "模型选源不得超过来源上限，所有候选必须进入采用或舍弃之一，不得遗漏",
                "舍弃来源必须逐条给出非空理由；URL 和优先级等事实只能沿用候选，不得由模型改写",
                "高优先级来源被舍弃或采用来源缺字段时，必须由人确认是提高上限还是补证",
                "重收拢必须保留同一批候选，不静默新增或丢失，并重新等待模型选源",
                "每条采用来源必须保留 http/https URL",
                "只有记录中批准的站点可读取；跨站重定向、超时、体积超限和非文本响应必须显式记为异常",
                "读取证据必须保留实际 URL、获取时间、HTTP 状态、内容摘要与 SHA-256；手工录入不得伪装成已读取",
            ],
        }
    if tool == "finish":
        excluded_count = len(result.get("excluded", []))
        missing_count = result.get("missing_count", 0)
        return {
            "tool": tool,
            "summary": f"{result.get('selected_count')}/{result.get('limit')} 条来源，舍弃 {excluded_count} 条，缺失 {missing_count} 个字段。",
            "status": "needs_attention" if excluded_count or missing_count else "healthy",
        }
    raise ValueError(f"未登记的工具：{tool}")


def local_observe(record: dict[str, Any]) -> dict[str, Any]:
    steps = []
    first = run_tool(record, "list_excluded")
    steps.append({"tool": "list_excluded", "args": {}, "result": first, "reason": "先确认舍弃数量"})
    if first["count"]:
        source = first["excluded"][0]
        detail = run_tool(record, "source_detail", {"id": source["id"]})
        steps.append(
            {
                "tool": "source_detail",
                "args": {"id": source["id"]},
                "result": detail,
                "reason": "读取首个舍弃来源的事实与缺失字段",
            }
        )
        branch = "excluded"
    else:
        branch = "clean"
    policy = run_tool(record, "field_policy")
    steps.append({"tool": "field_policy", "args": {}, "result": policy, "reason": "核对来源与字段规则"})
    finish = run_tool(record, "finish")
    steps.append({"tool": "finish", "args": {}, "result": finish, "reason": "已获得足够信息，结束观察"})
    return {
        "title": "观察结论",
        "branch": branch,
        "summary": finish["summary"],
        "steps": steps,
        "status": finish["status"],
    }


def demo() -> dict[str, Any]:
    created = create(
        {
            "topic": "三家 CRM 价格与坐席",
            "source_limit": "2",
            "fields": "price,seat",
            "sources": (
                "crm-a | https://a.example/pricing | A CRM | 官方定价页 | 5 | price=99;seat=5\n"
                "crm-b | https://b.example/pricing | B CRM | 官方定价页 | 5 | price=120;seat=10\n"
                "crm-c | https://c.example/pricing | C CRM | 官方定价页 | 3 | price=80"
            ),
        }
    )
    return {
        "created": created,
        "note": "CLI demo stops at awaiting_model: no synthetic or rule-based result is presented as formal model routing.",
    }
