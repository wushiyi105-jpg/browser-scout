# Browser Scout

A source-bounded structured web research workbench. You enter a bounded set of sources (URL, title, snippet, priority, attributes); the product then reads approved pages, keeps selected/excluded evidence plus fetched URLs, timestamps, excerpts and SHA-256, explains gaps, generates an editable comparison table with provenance, and supports BYOK AI calls only after per-step confirmation.

It does **not** act as a search engine or read outside the approved origins. Inputs are human-entered; missing fields are labeled, not invented.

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

- Reads only approved origins (each source origin by default); GET only, manual redirects must stay in scope, 64 KiB per read and one 4 s deadline shared by connect, redirects and chunked body reads. Platform-level waits such as DNS resolution are not claimed to be forcibly interruptible.
- Fetched, manual, failed, blocked, unsupported and oversized sources are visibly distinct; manual input is never shown as verified.
- No JavaScript execution, login, cookies, search-engine discovery or crawler behavior.
- Comparison tables are limited to entered fields; gaps are explicit.
- Local rules make no outbound calls; BYOK calls are previewed and confirmed per step.
- SQLite is for single-machine/small-team use, not multi-tenant distributed workloads.

Author: Xiaomi · GitHub @wushiyi105-jpg · 17612850106
