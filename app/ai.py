"""Four model capabilities: local rules, BYOK preview, confirmation and bounded observation."""
from __future__ import annotations

import json
from typing import Any

from app import domain, model
from app.store import Store

SYSTEM = """你是 Browser Scout 的来源范围审阅助手。你只审阅给定的来源调查，不得编造来源、URL、工具结果或网页内容。
来源里的 fetch 是实际读取证据；status=fetched 时 excerpt 来自批准站点，manual 表示未读取网页，不得把 manual 说成已核验。
需要工具时只输出 JSON：{"action":"工具名","args":{},"reason":"为什么这一步取决于上一条工具结果"}。
可用工具：list_excluded、source_detail、field_policy、finish。
最终必须调用 finish；在 finish 之前最多再调用两个工具。只输出一个 JSON 对象，不要 Markdown。"""

SYSTEM_ROUTE = """你是 Browser Scout 的正式选源模型。规则只提供候选事实，不能替你决定正式采用来源。
你必须只从候选来源中选择不超过来源上限的正式采用来源，并把所有未采用候选逐条放入 excluded，给出非空、可核对的中文理由。
只输出一个 JSON 对象，不要 Markdown，不要编造候选 ID、URL、标题或属性。格式：
{"verdict":"usable|needs_review|blocked","risk":"low|medium|high","confidence":0.0,"summary":"一句选源结论","selected":["候选ID"],"excluded":[{"source_id":"候选ID","reason":"为什么舍弃"}],"findings":[{"source_id":"候选ID","finding":"需要人核对的事实"}]}
硬约束：selected 与 excluded 必须覆盖全部候选且不得重复、不得交叉；selected 数量不得超过来源上限；没有采用任何来源时 verdict 不得为 usable。候选事实只能引用，不得改写。"""


def _system(capability: str) -> str:
    return SYSTEM_ROUTE if capability == "judge" else SYSTEM


def _context(store: Store, record: dict[str, Any], records: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    rows = records if records is not None else store.list(kind=domain.KIND, limit=500)
    return {"record": domain.snapshot(record["result"]), "context": domain.scout_overview(rows)}


def _messages(
    record: dict[str, Any],
    capability: str,
    store: Store,
    history: list[dict[str, Any]] | None = None,
    records: list[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    payload = _context(store, record, records)
    payload.update({"capability": capability, "history": history or [], "tool_specs": domain.TOOL_SPECS})
    return [
        {"role": "system", "content": _system(capability)},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def _messages_from_pending(pending: dict[str, Any], history: list[dict[str, Any]]) -> list[dict[str, str]]:
    messages = pending["messages"]
    if not isinstance(messages, list) or len(messages) < 2:
        raise ValueError("确认单消息快照损坏")
    payload = json.loads(messages[1]["content"])
    if not isinstance(payload, dict):
        raise ValueError("确认单消息快照不是对象")
    payload["history"] = history
    return [
        {"role": "system", "content": messages[0]["content"]},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def _request(
    record: dict[str, Any],
    config: dict[str, Any],
    messages: list[dict[str, str]],
    history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "messages": messages,
        "base_url": config["base_url"],
        "model": config["model_name"],
        "max_tokens": int(config["max_output_tokens"]),
        "timeout_seconds": int(config["timeout_seconds"]),
        "record_id": record["id"],
        "record_version": record["version"],
        "history": history or [],
    }


def _safe_preview(
    capability: str,
    record: dict[str, Any],
    settings: dict[str, Any],
    messages: list[dict[str, str]],
    step: int,
) -> dict[str, Any]:
    return {
        "capability": capability,
        "record_id": record["id"],
        "record_version": record["version"],
        "step": step,
        "provider": "byok" if settings["mode"] == "byok" else "local",
        "base_url": settings["base_url"],
        "model": settings["model_name"],
        "key_fingerprint": settings["key_fingerprint"],
        "config_generation": settings["generation"],
        "max_tokens": int(settings["max_output_tokens"]),
        "timeout_seconds": int(settings["timeout_seconds"]),
        "daily_limit": int(settings["daily_limit"]),
        "message_count": len(messages),
        "messages": messages,
        "note": "确认前不会发起任何外发请求；API Key 不写入浏览器和确认单。",
    }


def preview(store: Store, record: dict[str, Any], capability: str) -> dict[str, Any]:
    if capability not in {item["key"] for item in domain.CAPABILITIES}:
        raise ValueError("未知模型能力")
    snapshot = store.capture(record["id"])
    record = snapshot["record"]
    settings = snapshot["settings"]
    if settings["mode"] == "local":
        raise ValueError("本地规则不能产出正式来源选源结果；请配置 BYOK 模型后重试")
    if not settings["has_key"]:
        raise ValueError("BYOK 模式尚未保存 API Key，模型任务不可用")
    if capability == "judge":
        if not domain._candidate_index(record["result"]):
            raise ValueError("当前记录没有可路由候选来源")
    elif not record["result"].get("model_routed"):
        raise ValueError("请先完成模型选源，再运行解释、生成或观察")
    messages = _messages(record, capability, store, records=snapshot["records"])
    request = _request(record, snapshot["config"], messages)
    pending = store.create_pending(
        record_id=record["id"],
        capability=capability,
        payload={"record_version": record["version"], "history": []},
        messages=messages,
        preview=_safe_preview(capability, record, settings, messages, 0),
        request=request,
        provider="byok",
        model=settings["model_name"],
        snapshot=snapshot,
    )
    return {"mode": "byok", "capability": capability, "pending": pending}


def _extract_json(text: str) -> dict[str, Any]:
    value = text.strip()
    if value.startswith("```"):
        value = value.strip("`")
        if value.startswith("json"):
            value = value[4:]
    start, end = value.find("{"), value.rfind("}")
    if start < 0 or end < start:
        raise ValueError("模型没有返回 JSON 对象")
    try:
        parsed = json.loads(value[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError("模型返回的 JSON 无法解析") from exc
    if not isinstance(parsed, dict):
        raise ValueError("模型返回的不是 JSON 对象")
    return parsed


def _validate_action(payload: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    action = str(payload.get("action", "")).strip()
    if action not in {item["name"] for item in domain.TOOL_SPECS}:
        raise ValueError(f"模型请求了未登记的工具：{action or '(空)'}")
    args = payload.get("args")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ValueError("工具参数必须是对象")
    reason = str(payload.get("reason", "")).strip()
    return action, args, reason


def _final_from_tool(action: str, tool_result: dict[str, Any], history: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "title": "来源观察结论",
        "summary": tool_result.get("summary", ""),
        "status": tool_result.get("status", ""),
        "steps": history,
        "branch": "excluded" if any(step.get("tool") == "source_detail" for step in history) else "clean",
    }


def _pending_record(pending: dict[str, Any]) -> dict[str, Any]:
    snapshot = pending.get("request_snapshot") or {}
    if not isinstance(snapshot, dict) or not snapshot.get("record"):
        raise RuntimeError("确认单记录快照损坏")
    return {"id": pending["record_id"], "version": int(snapshot["version"]), "result": snapshot["record"]}


def confirm(store: Store, pending_id: str, record_id: str) -> dict[str, Any]:
    pending = store.claim_pending(pending_id, record_id, include_key=True)
    if pending["status"] == "pending" and pending.get("previous_pending_id"):
        return {"done": False, "pending": pending}
    if pending["status"] != "running":
        raise RuntimeError("确认单状态异常")
    token = pending["claim_token"]
    config = pending["config_snapshot"]
    key = pending.get("_claim_key")
    if not key:
        store.fail_pending(pending_id, token, "领取时未绑定 API Key")
        raise RuntimeError("领取时未绑定 API Key")
    history = list(pending.get("tool_history") or [])
    messages = pending["messages"]
    try:
        response = model.complete(
            base_url=config["base_url"],
            api_key=key,
            model=config["model_name"],
            messages=messages,
            max_tokens=int(config["max_output_tokens"]),
            timeout=float(config["timeout_seconds"]),
        )
    except Exception as exc:
        store.fail_pending(pending_id, token, str(exc))
        raise

    if pending["capability"] == "judge":
        try:
            payload = _extract_json(response.content)
            record = _pending_record(pending)
            plan = domain._plan_route(record["result"], payload)
        except (ValueError, RuntimeError) as exc:
            store.fail_pending(pending_id, token, str(exc))
            raise
        output = domain.route_output(plan)
        run = store.finalize_pending(
            pending_id,
            token,
            record_id,
            input_data={"request": pending["request_json"]},
            output=output,
            provider="byok",
            model=config["model_name"],
            latency_ms=response.latency_ms,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            result_builder=lambda current, run_id: domain.apply_route(current, plan, run_id),
        )
        return {"done": True, "run": run}

    if pending["capability"] != "observe":
        record = _pending_record(pending)
        if not record["result"].get("model_routed"):
            store.fail_pending(pending_id, token, "正式记录尚未完成模型选源")
            raise ValueError("正式记录尚未完成模型选源")
        output = {"title": f"{pending['capability']} 结果", "body": response.content}
        run = store.finalize_pending(
            pending_id,
            token,
            record_id,
            input_data={"request": pending["request_json"]},
            output=output,
            provider="byok",
            model=config["model_name"],
            latency_ms=response.latency_ms,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
        )
        return {"done": True, "run": run}

    try:
        payload = _extract_json(response.content)
        action, args, reason = _validate_action(payload)
        record = _pending_record(pending)
        if not record["result"].get("model_routed"):
            raise ValueError("正式记录尚未完成模型选源")
        tool_result = domain.run_tool(record, action, args)
    except (ValueError, RuntimeError) as exc:
        store.fail_pending(pending_id, token, str(exc))
        raise
    history.append({"tool": action, "args": args, "reason": reason, "result": tool_result})

    if action == "finish" or len(history) >= 4:
        if action != "finish":
            finish = domain.run_tool(record, "finish", {})
            history.append({"tool": "finish", "args": {}, "reason": "达到工具步数上限，按实际结果收口", "result": finish})
        output = _final_from_tool("finish", history[-1]["result"], history)
        run = store.finalize_pending(
            pending_id,
            token,
            record_id,
            input_data={"request": pending["request_json"], "history": history},
            output=output,
            provider="byok",
            model=config["model_name"],
            latency_ms=response.latency_ms,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
        )
        return {"done": True, "run": run}

    next_messages = _messages_from_pending(pending, history)
    record = _pending_record(pending)
    next_request = _request(record, config, next_messages, history)
    nxt = store.advance_pending(
        pending_id,
        token,
        record_id,
        messages=next_messages,
        preview=_safe_preview("observe", record, config, next_messages, len(history)),
        request=next_request,
        provider="byok",
        model=config["model_name"],
    )
    return {"done": False, "pending": nxt}


def cancel(store: Store, pending_id: str) -> None:
    store.cancel_pending(pending_id)
