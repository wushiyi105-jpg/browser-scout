# Browser Scout

A source-bounded structured web research workbench. You enter a bounded set of sources (URL, title, snippet, priority, attributes), and the product keeps selected/excluded evidence, explains gaps, generates an editable comparison table with URLs, and supports BYOK AI calls only after per-step confirmation.

It does **not** crawl the web, act as a search engine, or verify live page content. Inputs are human-entered; missing fields are labeled, not invented.

## Features

- Multi-page workbench: landing, dashboard, records, create, detail, AI runs, pending confirmation, settings, help.
- Source limit, priority ordering, selected/excluded lists, missing-field tracking and reasons.
- Four AI capabilities: `judge`, `explain`, `generate`, and a bounded `observe` tool loop (`list_excluded → source_detail → field_policy → finish`).
- BYOK preview and per-step confirmation bound to record version, source digest, config generation, send digest and tool history.
- SQLite persistence, versioned migrations (schema 3), record versions, resumable pending steps and daily BYOK budget.
- API keys encrypted server-side; keys are never rendered or exported.
- Remote CI: lint, Python 3.10/3.12 tests, wheel and browser UI evidence using a synthetic HTTP model.

## Run

```bash
python -m pip install -e ".[dev]"
python -m app.cli demo
python -m app.cli serve --port 8080
```

Default database: `data/browser-scout.db`; override with `--db` or `BROWSER_SCOUT_DB`.

## Source format

```text
id | URL | title | snippet | priority 1-5 | key=value;key=value
```

The legacy `URL | title | snippet | attrs` form is accepted and receives generated IDs and priority 3.

## Boundaries

- No live crawling or live-content verification.
- Comparison tables are limited to entered fields; gaps are explicit.
- Local rules make no outbound calls; BYOK calls are previewed and confirmed per step.
- SQLite is for single-machine/small-team use, not multi-tenant distributed workloads.

Author: Xiaomi · GitHub @wushiyi105-jpg · 17612850106
