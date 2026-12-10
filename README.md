# Night Watch — Real-Time Bank Fraud Rule Engine (`bytecity-night-watch-nstu-proloy`)

**Team:** `NSTU_Proloy`  
**Event:** Byte City AI Hackathon · RUET CSE Fest 2K27 · Mission 01 (Online Preliminary)

Night Watch is a deterministic, per-session serialized real-time fraud rule engine exposing `GET /health` and `POST /decide` over HTTP/JSON. It pairs a zero-AI deterministic execution core (sequencing, ledger, feature computation, strict Rule Language evaluation) with a hybrid LLM + deterministic Rule Language §1.7 compiler.

---

## Architecture

- **HTTP & Validation (`nightwatch/app.py`, `nightwatch/validate.py`)**
  - Parses raw JSON bodies without framework 422 overrides, emitting exact `400` codes (`MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`).
  - Rejects invalid events before touching session state or consuming `seq` turns.
- **Per-Session Sequencer & Idempotency (`nightwatch/session.py`)**
  - Isolated state per `session_id`; strictly serialized by an `asyncio.Lock`.
  - Buffers out-of-order events, arms a single `gap_timeout_ms` (1500 ms) timer per gap, returns `409 STALE_SEQ` for late dropped sequences, and enforces payload idempotency (`409 PAYLOAD_MISMATCH` on divergent payloads, canonical digest excluding `received_at`).
- **Money Pipeline & Ledger (`nightwatch/pipeline.py`)**
  - Implements steps 1–7: money-in credit (even on frozen accounts), frozen-account check, available-balance check, rule engine evaluation, Dhaka-hour hold capacity enforcement, freeze action execution, and reservation/capture/release semantics for `HOLD` and `ANALYST_VERDICT` (including `INTERNAL` transfers and `confirmed_fraud` payee tracking).
- **Table-Driven Features & Rule Evaluator (`nightwatch/keywords.py`, `nightwatch/features.py`, `nightwatch/engine.py`)**
  - Computes all 36 `event.*` fields, 8 built-in facts, and 49 `f.*` history features with inclusive window bounds `[t - W*60, t]`, Dhaka calendar math, and exact fact echoing for all enabled rules.
  - Enforces strict JSON type comparisons (`bool != int`), NFC + case-insensitive `contains_any`, priority/codepoint tie-breaking, and `stop` flags.
- **Hybrid Rule Compiler (`nightwatch/compiler.py`, `nightwatch/deterministic_parser.py`, `nightwatch/prompts/condition.md`)**
  - Deterministically parses outcomes (`decision`, `reason`, `freeze`, `stop`) while ignoring quoted memo literals.
  - Compiles enabled rules in parallel with text caching, supports Gemini, Anthropic, OpenAI, or OpenRouter via environment variables, runs `lint_condition` + 1 automatic feedback retry, and falls back to the deterministic Rule Language §1.7 parser so valid `SESSION_START` / `RULES_UPDATE` events never return `422`.

---

## Tech Stack & Open-Source Libraries

- **Language / Runtime:** Python 3.11+ (single-process `uvicorn --workers 1`)
- **Libraries:**
  - `fastapi` — async HTTP server
  - `uvicorn[standard]` — ASGI server
  - `httpx` — async HTTP client for LLM compilation & replay testing
  - `python-dotenv` — `.env` configuration loader
  - `pytest`, `pytest-asyncio` — automated unit, concurrency, chaos, and Night 0 E2E tests

---

## AI Tools Used

- **Development Assistance:** Antigravity (Google DeepMind agentic coding assistant) for architecture, implementation, verification, and test authoring.
- **In-Service Rule Compilation (Optional / Configurable):** Supports Google Gemini (`gemini-2.5-flash`), Anthropic Claude (`claude-haiku-4-5-20251001`), OpenAI (`gpt-4.1-mini`), or OpenRouter via API keys in environment variables, paired with a deterministic Rule Language §1.7 fallback parser.

---

## Setup & Local Run

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# Linux/macOS:       source .venv/bin/activate
pip install -r requirements.txt

# Optional: configure an LLM API key for unseen phrasing generalization
cp .env.example .env

# IMPORTANT: Run exactly ONE worker process because night state lives in memory
uvicorn nightwatch.app:app --host 0.0.0.0 --port 8000 --workers 1
```

---

## Verification

```bash
# Run full automated test suite (validation, operators, all 49 features, ledger, 30-way concurrency, OOO, isolation, compiler, Night 0 E2E)
python -m pytest -v

# Replay Night 0 against a running server instance
python -m tests.replay_night0 http://localhost:8000
```

---

## Deployment Notes

Deploy using the included `Dockerfile` on any always-on HTTPS host (e.g., Railway, Render always-on, Fly.io with single instance):
- Keep **`--workers 1`** and **1 replica** (never scale horizontally across processes, or sessions would split).
- Set one LLM API key (`GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, or `OPENROUTER_API_KEY`) as a platform secret (never commit secrets).
- Pre-warm `GET /health` after deployment and verify `python -m tests.replay_night0 https://<your-host>`.
