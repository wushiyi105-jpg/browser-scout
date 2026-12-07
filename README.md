# Browser Scout

把来源收进调查范围，在批准站点内读取原文，把 URL、取舍、缺失字段和可回查证据留在同一条记录里。

Browser Scout 是一个**限定来源的结构化网页调查工作台**：你录入一组候选来源（URL、标题、摘要、优先级、属性），产品按来源上限与字段完整度收拢；随后只在记录批准的站点内读取原文，保留实际 URL、获取时间、HTTP 状态、原文片段与 SHA-256，再用判断、解释、生成、观察四项能力复核，并生成带出处与读取状态的可编辑比较表。它不做搜索引擎，不访问批准范围外的站点，也不把“输入摘要”伪装成线上事实。

## 功能

- **多页工作台**：首页、工作台、调查列表、新建、详情、AI 记录、运行详情、待确认、模型设置、帮助。
- **来源收拢**：`source_limit` 上限、`priority` 优先级、字段缺失标记；超出上限的来源进入舍弃列表并写明原因。
- **受控网页读取**：只访问记录的 `allow_origins`（留空时为来源自身站点）；只发 GET，手动跟随最多 3 次重定向且每次都必须留在批准范围；单页最多 64 KiB，连接、重定向和正文分片共享同一 4 秒总截止时间；成功、404、超时、超范围重定向、非文本与超体积都写入来源证据。DNS 解析等平台级不可中断等待不承诺可强制中断。
- **四项 AI 能力**
  - `judge`：本地规则判断可用性、风险、被舍弃的高优先级来源与缺失字段。
  - `explain`：解释为什么这版来源范围是这样，引用采用来源 URL。
  - `generate`：生成带 URL 的 Markdown 比较表与补证清单，可继续编辑。
  - `observe`：有界工具循环，按真实工具结果分支 `list_excluded → source_detail → field_policy → finish`，无舍弃时跳过 `source_detail`。
- **BYOK 逐次确认**：每次模型调用先落确认单，绑定记录版本、来源摘要、配置代际、发送内容摘要与工具历史；配置或记录变化会让确认单失效。
- **持久化与恢复**：SQLite、版本化迁移（schema 3）、记录版本、AI 运行与待确认状态；完成步骤可恢复，不重复发送。
- **每日预算**：按服务端日期限制 BYOK 调用次数，跨日重置。
- **安全**：API Key 服务端加密保存，页面与导出都不回显 Key；导出带 `key_material_included: false`。
- **可复验证据**：远端 CI 跑 lint、双 Python 版本测试、wheel 构建和真实浏览器 UI 证据（合成 HTTP 模型，不使用真实 Key）。

## 快速开始

```bash
python -m pip install -e ".[dev]"
python -m app.cli demo
python -m app.cli serve --port 8080
```

打开 `http://127.0.0.1:8080`。默认数据库 `data/browser-scout.db`，可用 `--db` 或 `BROWSER_SCOUT_DB` 指定。

## 输入格式

每行一个来源：

```text
id | URL | 标题 | 摘要 | 优先级1-5 | key=value;key=value
```

示例：

```text
crm-a | https://a.example/pricing | A CRM | 官方定价页 | 5 | price=99;seat=5
crm-b | https://b.example/pricing | B CRM | 官方定价页 | 4 | price=120
```

兼容旧的 `URL | 标题 | 摘要 | 属性` 四段格式，自动生成 `s1/s2/...`、优先级 3。字段列表最多 12 个，来源最多 200 条，来源上限 1–50；单次读取最多 20 条。

## 测试与 CI

```bash
python -m ruff check app tests scripts
python -m pytest tests -q
```

CI 在 GitHub Actions 上运行：`lint`、Python 3.10/3.12 测试、wheel、`ui-evidence` 五个 job。UI 证据只访问本机 HTTP 与合成 OpenAI 兼容端点，不发送真实模型请求。

## 产品边界

- 来源、摘要、属性仍可人工录入；只有用户点击“读取批准来源”后才访问批准站点。未读取来源始终标为“手工”，读取失败会显式标为异常。
- 读取只发 GET，不执行 JavaScript、不登录、不携带 Cookie；不做搜索引擎或全网抓取，也不保证页面在读取后不变。
- 比较表只基于输入字段，不推断未录入的事实；缺失字段会明确标出。
- 本地规则模式零外发；BYOK 模式逐次预览确认，失败或结果未知的请求不会自动重发。
- SQLite 面向单机/小团队并发；不是多租户或分布式任务系统。
- 不是通用爬虫、浏览器自动化代理或搜索引擎替代品；不绕过登录、付费墙或反爬限制。

作者：小米 · GitHub @wushiyi105-jpg · 17612850106
