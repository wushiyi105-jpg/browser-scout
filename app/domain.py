from urllib.parse import urlparse

TITLE = "Browser Scout"
TAGLINE = "对限定来源做结构化调查，输出带 URL 出处的比较表，而不是一堆无法追溯的结论。"
KIND = "scout_report"
FIELDS = [
    {"name": "topic", "label": "调查主题", "type": "text", "required": True, "placeholder": "三家 CRM 的价格"},
    {"name": "sources", "label": "来源（每行：URL | 标题 | 摘要 | key=value;key=value）", "type": "textarea", "required": True, "placeholder": "https://a.example | A | 摘要 | price=99;seat=5"},
    {"name": "fields", "label": "比较字段（逗号分隔）", "type": "text", "required": True, "placeholder": "price,seat"},
]
ACTIONS = [{"value": "report", "label": "生成比较报告"}]


def _sources(raw):
    rows = []
    for line in str(raw).splitlines():
        if not line.strip():
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 3:
            raise ValueError("来源格式必须是 URL | 标题 | 摘要 | 属性")
        attrs = {}
        if len(parts) > 3:
            for pair in parts[3].split(";"):
                if "=" in pair:
                    key, value = pair.split("=", 1)
                    attrs[key.strip()] = value.strip()
        rows.append({"url": parts[0], "title": parts[1], "snippet": parts[2], "attrs": attrs, "domain": urlparse(parts[0]).netloc})
    if not rows:
        raise ValueError("至少需要一个来源")
    return rows


def create(p, existing=None):
    sources = _sources(p.get("sources", ""))
    fields = [f.strip() for f in str(p.get("fields", "")).split(",") if f.strip()]
    for source in sources:
        source["missing"] = [f for f in fields if f not in source["attrs"]]
    return {
        "topic": p.get("topic", ""),
        "fields": fields,
        "sources": sources,
        "status": "collected",
        "summary": f"{p.get('topic', '')}: {len(sources)} 个来源, {sum(len(s['missing']) for s in sources)} 个缺失字段",
    }


def act(record, action, form):
    if action != "report":
        raise ValueError("未知操作")
    result = dict(record["result"])
    header = "| 来源 | " + " | ".join(result["fields"]) + " |"
    sep = "| --- | " + " | ".join("---" for _ in result["fields"]) + " |"
    rows = []
    for source in result["sources"]:
        rows.append(f"| [{source['title']}]({source['url']}) | " + " | ".join(source["attrs"].get(f, "缺失") for f in result["fields"]) + " |")
    result["markdown"] = "\n".join([header, sep] + rows)
    result["status"] = "reported"
    result["summary"] = f"{result['topic']}: 已生成 {len(rows)} 行比较表"
    return result


def demo():
    created = create({"topic": "CRM 价格", "sources": "https://a.example | A | 摘要 | price=99;seat=5\nhttps://b.example | B | 摘要 | price=120", "fields": "price,seat"})
    return {"created": created, "action": act({"result": created}, "report", {})}
