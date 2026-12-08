# Browser Scout

A source-bounded structured web research workbench. You enter a candidate set of sources (URL, title, snippet, priority, attributes); the record stores candidate facts only. A BYOK model must then select the formally adopted sources and give a non-empty reason for every excluded candidate. The server validates the plan, rebuilds source facts itself and writes the route atomically. Only after that can the product read approved pages, explain gaps, generate an editable comparison table with provenance, and export the record.

It does **not** act as a search engine or read outside the approved origins. Inputs are human-entered; missing fields are labeled, not invented. Local rule mode cannot produce a formal source selection.

## Features

- Multi-page workbench: landing, dashboard, records, create, detail, AI runs, pending confirmation, settings, help.
- Candidate index plus formal model routing: source limit, priority, missing-field tracking, `selected` and `excluded` with explicit reasons.
- Route validation: selected count within the limit, real and non-duplicate IDs, no overlap, the union must cover every candidate, reasons 1–300 chars. An empty selection is allowed but must stay `needs_review` with `model_routed=true`.
- Four AI capabilities: formal `judge` routing, `explain`, `generate`, and a bounded `observe` tool loop (`list_excluded → source_detail → field_policy → finish`). Non-judge capabilities, fetches, memos and exports are refused before routing.
- BYOK preview and per-step confirmation bound to record version, candidate digest, config generation, send digest and tool history.
- SQLite persistence, versioned migrations (schema 3), record versions, resumable pending steps and daily BYOK budget.
- The route and its `ai_runs` row are written in one transaction; a record-version CAS failure rolls the whole write back.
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
- Local rules make no outbound calls but cannot produce a formal source selection; BYOK calls are previewed and confirmed per step.
- The model may only return candidate IDs and exclusion reasons; URL, title, priority and attributes remain server-owned facts.
- SQLite is for single-machine/small-team use, not multi-tenant distributed workloads.

Author: Xiaomi · GitHub @wushiyi105-jpg · 17612850106
