"""Source-bound web research: choose a limited source set, keep provenance and gaps."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from urllib.parse import urlparse

TITLE = "Browser Scout"
TAGLINE = "把来源收进调查范围，把 URL、取舍和缺失字段留在同一条记录里。"
VERSION = "0.2.0"
KIND = "scout_report"

STATUS_LABEL = {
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
]
ACTIONS = [{"value": "rescout", "label": "按新上限重收拢"}]
CAPABILITIES = [
    {"key": "judge", "label": "判断", "hint": "判断来源范围是否可信、是否有高优先级来源被舍弃"},
    {"key": "explain", "label": "解释", "hint": "用 URL 与缺失字段解释每个来源为什么被采用或舍弃"},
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


def _with_completeness(source: dict[str, Any], field_count: int) -> dict[str, Any]:
    item = dict(source)
    item["completeness"] = round((field_count - len(item["missing"])) / field_count, 4) if field_count else 0.0
    return item


def _select(sources: list[dict[str, Any]], limit: int, field_count: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ranked = sorted(
        [_with_completeness(item, field_count) for item in sources],
        key=lambda item: (-int(item["priority"]), len(item["missing"]), str(item["id"])),
    )
    selected = ranked[:limit]
    excluded = [{**item, "reason": "超出上限"} for item in ranked[limit:]]
    return selected, excluded


def _result(
    topic: str,
    fields: list[str],
    limit: int,
    selected: list[dict[str, Any]],
    excluded: list[dict[str, Any]],
) -> dict[str, Any]:
    count = len(selected)
    missing_count = sum(len(item["missing"]) for item in selected)
    check_limit = {"key": "limit", "label": "来源未超上限", "ok": count <= limit, "detail": f"{count}/{limit} 条"}
    check_cover = {"key": "coverage", "label": "至少采用一条来源", "ok": bool(selected), "detail": f"{count} 条采用"}
    check_url = {
        "key": "provenance",
        "label": "采用来源均有 URL",
        "ok": all(str(item.get("url", "")).startswith(("http://", "https://")) for item in selected),
        "detail": f"{count} 条带 URL",
    }
    check_missing = {
        "key": "missing",
        "label": "缺失字段已标出",
        "ok": True,
        "detail": f"{missing_count} 个缺失字段" if missing_count else "字段完整",
    }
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
        "checks": [check_limit, check_cover, check_url, check_missing],
        "resolution": {},
        "memo": "",
        "markdown": "",
    }


def create(payload: dict[str, Any], existing: Any = None) -> dict[str, Any]:
    del existing
    topic = _text(payload.get("topic", ""), "调查主题", 120)
    limit = _int(payload.get("source_limit", payload.get("budget_tokens", 0)), "来源上限", 1, _MAX_LIMIT)
    fields = _fields(payload.get("fields", ""))
    sources = _sources(payload.get("sources", ""), fields)
    selected, excluded = _select(sources, limit, len(fields))
    return _result(topic, fields, limit, selected, excluded)


def act(record: dict[str, Any], action: str, form: dict[str, Any]) -> dict[str, Any]:
    if action != "rescout":
        raise ValueError("未知操作")
    raw_limit = form.get("source_limit", form.get("note", record["result"].get("limit", 0)))
    limit = _int(raw_limit, "来源上限", 1, _MAX_LIMIT)
    result = record["result"]
    fields = list(result.get("fields", []))
    sources = [
        {key: value for key, value in item.items() if key not in {"reason", "completeness"}}
        for item in [*result.get("selected", []), *result.get("excluded", [])]
    ]
    selected, excluded = _select(sources, limit, len(fields))
    updated = _result(str(result.get("topic", "")), fields, limit, selected, excluded)
    updated["status"] = "rescouted"
    updated["summary"] = f"{updated['topic']}: 采用 {len(selected)}/{limit} 条来源，{updated['missing_count']} 个缺失字段（已重收拢）"
    return updated


def save_memo(record: dict[str, Any], form: dict[str, Any]) -> dict[str, Any]:
    memo = str(form.get("memo", "")).strip()
    if len(memo) > 500:
        raise ValueError("备注不能超过 500 个字符")
    result = dict(record["result"])
    result["memo"] = memo
    return result


def snapshot(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "topic": result.get("topic"),
        "fields": result.get("fields", []),
        "limit": result.get("limit"),
        "selected": result.get("selected", []),
        "excluded": result.get("excluded", []),
        "selected_count": result.get("selected_count"),
        "remaining": result.get("remaining"),
        "utilization": result.get("utilization"),
        "missing_count": result.get("missing_count"),
        "status": result.get("status"),
        "checks": result.get("checks", []),
        "resolution": result.get("resolution", {}),
        "memo": result.get("memo", ""),
        "markdown": result.get("markdown", ""),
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


def _table(result: dict[str, Any]) -> str:
    fields = result.get("fields", [])
    header = "| 来源 | " + " | ".join(fields) + " |"
    sep = "| --- | " + " | ".join("---" for _ in fields) + " |"
    rows = []
    for source in result.get("selected", []):
        rows.append(
            f"| [{source['title']}]({source['url']}) | "
            + " | ".join(source["attrs"].get(field, "缺失") for field in fields)
            + " |"
        )
    return "\n".join([header, sep, *rows])


def local_output(capability: str, record: dict[str, Any], records: list[dict[str, Any]]) -> dict[str, Any]:
    result = record["result"]
    selected = result.get("selected", [])
    excluded = result.get("excluded", [])
    overview = scout_overview(records)
    high_excluded = [item for item in excluded if int(item.get("priority", 0)) >= 4]
    missing = sorted({field for item in selected for field in item.get("missing", [])})
    if capability == "judge":
        if not selected:
            verdict, risk = "blocked", "high"
        elif high_excluded or missing:
            verdict, risk = "needs_review", "medium"
        else:
            verdict, risk = "usable", "low"
        findings = [
            {"source_id": item["id"], "finding": f"优先级 {item['priority']} 的来源因上限被舍弃"}
            for item in high_excluded[:5]
        ]
        if missing:
            findings.append({"source_id": record["id"], "finding": f"采用来源缺少字段：{'、'.join(missing[:8])}"})
        return {
            "verdict": verdict,
            "risk": risk,
            "confidence": 0.86,
            "findings": findings,
            "missing": missing,
            "next_action": "先核对被舍弃的高优先级来源与缺失字段，再决定是否提高来源上限或补证",
        }
    if capability == "explain":
        body = (
            f"当前调查共 {overview['total']} 条记录，本记录上限 {result.get('limit')} 条，"
            f"采用 {len(selected)} 条，舍弃 {len(excluded)} 条，缺失字段 {result.get('missing_count', 0)} 个。"
        )
        if selected:
            body += " 采用：" + "、".join(f"{item['title']}（{item['domain']}，优先级 {item['priority']}）" for item in selected[:8]) + "。"
        if excluded:
            body += " 舍弃：" + "、".join(f"{item['title']}（{item.get('reason', '超出上限')}）" for item in excluded[:8]) + "。"
        if missing:
            body += " 仍缺：" + "、".join(missing[:8]) + "。"
        return {
            "title": "这版来源范围为什么这样定",
            "body": body,
            "citations": [item["url"] for item in selected[:12]],
            "uncertainties": ["摘要与属性是人工录入，未做网页抓取校验"],
        }
    if capability == "generate":
        markdown = _table(result)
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
    {"name": "list_excluded", "description": "列出当前调查因来源上限被舍弃的来源", "args": {}},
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
                "采用来源数不得超过来源上限",
                "先按优先级，再按缺失字段少、ID 排序",
                "超出上限的来源必须进入舍弃列表并说明原因",
                "高优先级来源被舍弃或采用来源缺字段时，必须由人确认是提高上限还是补证",
                "重收拢必须保留同一批来源，不静默新增或丢失",
                "每条采用来源必须保留 http/https URL",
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
    return {"created": created, "action": act({"result": created}, "rescout", {"source_limit": "1"})}
