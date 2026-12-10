# Night Watch — Real-Time Bank Fraud Rule Engine (`bytecity-night-watch-nstu-proloy`)

**Team:** `NSTU_Proloy`  
**Event:** Byte City AI Hackathon · RUET CSE Fest 2K27 · Mission 01 (Online Preliminary)  
**Live Service:** `https://night-watch-hw5g.onrender.com`

Night Watch is a real-time fraud rule engine exposing `GET /health` and `POST /decide` over HTTP/JSON, plus a zero-dependency interactive web workbench UI on `GET /` (browser `Accept: text/html`) and `GET /ui` (while JSON API probes on `GET /` continue receiving `{"status": "ok", "service": "night-watch"}`). It combines a **100% deterministic transaction core** (strict boundary validation, per-session `seq` ordering, ledger accounting, built-in/windowed features, and strict Rule Language execution) with a **hybrid LLM + deterministic Rule Language §1.7 compiler** for translating spoken English fraud rules at `SESSION_START` and `RULES_UPDATE`.

---

## Architecture & Repository Layout

```text
.
├── nightwatch/
│   ├── app.py                   # FastAPI server (/, /health, /decide), raw JSON parsing, startup TLS warm-up
│   ├── validate.py              # Strict envelope & per-event validation -> exact 400 error codes
│   ├── session.py               # Per-session isolated state, async lock, shielded OOO sequencer & gap timer
│   ├── pipeline.py              # Money pipeline (steps 1-7), holds, freezes, ANALYST_VERDICT
│   ├── engine.py                # Strict operators, AST evaluator, priority/stop combiner, fact echo
│   ├── features.py              # Table-driven 49-feature engine + 8 built-in facts (Dhaka clock, reverse scan)
│   ├── keywords.py              # Authoritative Rule Language §2 keyword table, enums & §7.3 schema fields
│   ├── models.py              # Typed domain dataclasses (CompiledRule, Ruleset, Hold)
│   ├── compiler.py              # Parallel LLM rule compiler, lint validator, retry, dedup & caching
│   ├── deterministic_parser.py  # Deterministic outcome parser & Rule Language §1.7 fallback parser
│   ├── ui.html                  # Zero-dependency interactive Workbench UI (/ & /ui)
│   └── prompts/condition.md     # System prompt & few-shot examples for condition compilation
├── tests/
│   ├── fixtures/Night_Watch_Night_0.json
│   ├── replay_night0.py         # Async HTTP Night 0 replay harness with <= 5000ms latency enforcement
│   ├── test_validate.py         # All 400 error codes, strict int/bool/null/timestamp traps
│   ├── test_engine.py           # Strict operators, type mismatches, priority ties, stop & fact echo
│   ├── test_features.py         # All 49 features + 8 built-in facts + boundary inclusiveness
│   ├── test_pipeline.py         # Ledger, holds, capacity, freezes, INTERNAL credits, verdicts
│   ├── test_sequencer.py        # Gap timeout, STALE_SEQ, PAYLOAD_MISMATCH, 30-way concurrency, shielding
│   ├── test_isolation.py        # Multi-session isolation with overlapping IDs and seqs
│   ├── test_compiler.py         # Outcome parsing, §1.7 conventions, 31-case matrix, lint, mocked LLM retry/fallback
│   ├── test_chaos_stress.py     # >32-bit integers, Dhaka midnight rollover, 5-night concurrent chaos
│   ├── test_full_e2e_scenarios.py # Multi-night E2E across all 5 fraud families + chaos conditions
│   └── test_night0_e2e.py       # Full Night 0 E2E ASGI verification + root/HEAD checks
├── app.py                       # Root ASGI alias (`uvicorn app:app`)
├── Dockerfile                   # Single-worker container build (`--workers 1 --timeout-keep-alive 30`)
├── Procfile                     # Single-worker PaaS start command (`--workers 1`)
├── render.yaml                  # Render blueprint configured for OpenAI `gpt-5.4-mini` and `/health`
├── requirements.txt
└── .env.example
```

---

## Tech Stack & Open-Source Libraries

- **Language / Runtime:** Python 3.11+ (tested on Python 3.14; containerized on `python:3.12-slim`)
- **Concurrency Model:** Single-process `asyncio` event loop (`uvicorn --workers 1`) with per-session `asyncio.Lock` serialization and shielded pump execution
- **Open-Source Libraries:**
  - `fastapi` — HTTP routing (`/`, `/health`, `/decide`) using raw request bodies to enforce exact `400`/`409` JSON error contracts
  - `uvicorn[standard]` — ASGI HTTP server with HTTP keep-alive
  - `httpx` — async REST client with connection pooling/TLS warm-up for LLM compilation & live replay testing
  - `python-dotenv` — `.env` environment variable loading
  - `pytest`, `pytest-asyncio` — automated unit, concurrency, chaos, and Night 0 E2E tests

---

## AI Models & Coding Assistants Used

### 1. Coding Assistant (Development)
- **Antigravity (Google DeepMind agentic coding assistant, powered by Gemini):** Used during the contest build window for architecture design, module implementation, Rule Language §1.7 prompt/linter engineering, edge-case auditing, and writing the automated test suite.

### 2. Runtime AI Models (Rule Compilation Only)
No AI is used in the per-transaction decision path; once compiled, rules execute deterministically. At `SESSION_START` and `RULES_UPDATE`, [nightwatch/compiler.py](nightwatch/compiler.py) compiles spoken English rule conditions (`when`) in parallel with strict `lint_condition` verification, in-flight deduplication, text caching, and one automatic feedback retry.

- **Active Production Configuration (Render):** `LLM_PROVIDER=openai`, `LLM_MODEL=gpt-5.4-mini` (configured with `reasoning_effort="none"` and `temperature=0.0` for low-latency deterministic JSON compilation).

| Provider | Supported Model(s) | Env Variable |
|---|---|---|
| OpenAI (Active) | `gpt-5.4-mini` (override via `LLM_MODEL`; default `gpt-4.1-mini`) | `OPENAI_API_KEY` |
| Google Gemini | `gemini-2.5-flash` (`thinkingBudget=0`) | `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) |
| Anthropic Claude | `claude-haiku-4-5-20251001` | `ANTHROPIC_API_KEY` |
| OpenRouter | `google/gemini-2.5-flash` | `OPENROUTER_API_KEY` |

- **Deterministic Safety & Fallback:** Rule outcomes (`decision`, `reason`, `freeze`, `stop`) are always extracted deterministically with quoted memo strings masked ([nightwatch/deterministic_parser.py](nightwatch/deterministic_parser.py)). If no API key is configured or an LLM call fails/times out, the compiler falls back automatically to the deterministic Rule Language §1.7 parser so valid rulesets never emit `422`.

---

## Setup Instructions

### 1. Clone & Install Dependencies

```bash
git clone https://github.com/Tasin96/bytecity-night-watch-nstu-proloy.git
cd bytecity-night-watch-nstu-proloy

python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate

pip install -r requirements.txt
```

### 2. Configure Environment Variables

Copy `.env.example` to `.env` (never commit `.env`):

```bash
# Windows PowerShell:
Copy-Item .env.example .env
# Linux / macOS:
# cp .env.example .env
```

Available variables:
- `OPENAI_API_KEY` / `GEMINI_API_KEY` / `GOOGLE_API_KEY` / `ANTHROPIC_API_KEY` / `OPENROUTER_API_KEY` — set **one** key to enable LLM rule compilation (optional; deterministic fallback works offline).
- `LLM_PROVIDER` — provider override (`openai`, `gemini`, `anthropic`, `openrouter`).
- `LLM_MODEL` — model override (e.g., `gpt-5.4-mini`).
- `LLM_TIMEOUT_SECONDS` — per-call LLM HTTP timeout (default `3.2`, keeping `/decide` well under `5s`).
- `LLM_TOTAL_BUDGET_SECONDS` — total per-rule LLM compile budget including retry (default `3.8` before instant deterministic fallback).
- `LOG_LEVEL` — logging level (default `INFO`).

### 3. Run Locally

> **Critical:** Always start Uvicorn with `--workers 1`. Session state lives in memory; multiple worker processes would split a `session_id` across processes.

```bash
uvicorn nightwatch.app:app --host 0.0.0.0 --port 8000 --workers 1
# or using the root alias:
uvicorn app:app --host 0.0.0.0 --port 8000 --workers 1
```

Quick smoke check:
```bash
curl http://localhost:8000/health
# {"status":"ok"}
```

### 4. Run with Docker

```bash
docker build -t nightwatch .
docker run -d -p 8000:8000 --env-file .env --name nightwatch nightwatch
```

---

## Request Lifecycle (Code Walkthrough)

```text
POST /decide
  ├─► Raw JSON parse (reject NaN/non-object -> 400 MALFORMED_JSON)
  ├─► validate_envelope / validate_event (no state mutation -> 400 errors)
  └─► Session.submit(ev) [isolated per session_id]
        ├─► duplicate seq -> cached response or 409 PAYLOAD_MISMATCH
        ├─► seq < next_seq -> 409 STALE_SEQ
        └─► buffer in pending[seq] (prewarm RULES_UPDATE if behind gap)
              └─► shielded _pump under per-session asyncio.Lock, strictly in seq order:
                    ├─► SESSION_START / RULES_UPDATE -> RuleCompiler (LLM + lint + §1.7 fallback)
                    ├─► ANALYST_VERDICT -> release/capture hold + confirmed_fraud payee update
                    └─► Money event -> credit -> frozen -> funds -> RuleEngine -> hold cap -> freeze -> ledger
```

---

## Verification & Testing

Run the full automated test suite (32 tests covering validation, unlisted-field isolation, strict operators, all 49 features, ledger/holds/verdicts, 30-way concurrency, OOO gap timeouts, disconnect shielding, session isolation, compiler lint/fallback/timeouts, >32-bit & midnight rollovers, multi-night chaos, all 5 fraud families, and Night 0 E2E):

```bash
python -m pytest -v
```

Replay `Night_Watch_Night_0.json` against a running local or deployed server:

```bash
python -m tests.replay_night0 http://localhost:8000
# or against production:
python -m tests.replay_night0 https://night-watch-hw5g.onrender.com
```

---

## Deployment Checklist

1. Deployed via [render.yaml](render.yaml) / [Dockerfile](Dockerfile) (`--workers 1`, 1 instance) at `https://night-watch-hw5g.onrender.com` with `OPENAI_API_KEY` set in Render Environment Variables (never in git).
2. `GET /health` and `python -m tests.replay_night0 https://night-watch-hw5g.onrender.com` verified live.
3. Record final commit hash (`git rev-parse HEAD`) and make no commits or redeploys after the **10:00 PM** submission lock.
