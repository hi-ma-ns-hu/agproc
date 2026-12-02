# AgProc

AgProc is a multi-channel agricultural procurement agent — it can call farmers or take their calls (voice), or converse with them over text (messaging), holding an open, goal-directed conversation to collect and qualify a produce lot: what crop, how much, what grade, expected price, pickup location, availability. Rather than reading a rigid script, it reasons about what the farmer actually says, handles corrections and digressions, and reaches a justified procurement judgment by the end of the conversation.

---

## What's here

- **FastAPI app factory** (`app.py`) with graceful shutdown (drains in-flight requests on `SIGTERM`, `/health/ready` returns 503 while draining) and a request-timing middleware.
- **Typed settings** (`config.py`, pydantic-settings) — loads from real env vars, falls back to `.env` locally, crashes loudly at startup if a required field is missing.
- **Procurement conversation engine** (`services/`) — the actual agent logic, channel-agnostic:
  - `agent.py` — `conversation()`, the one-turn state machine: builds the prompt, calls the LLM
    (with an optional tool-calling round-trip), applies extracted updates to the claimed record,
    qualifies the lot once it's complete, and fires a closing turn once qualification lands.
  - `contract.py` / `schema.py` — the LLM's structured output contract (`ConversationOutput`,
    `ExtractedField`, `MeasureValue`) versus the internal record (`ClaimedRecord`,
    `ConversationState`, `Qualification`).
  - `extraction.py` — validates and applies each extracted field to the record; converts quantity/price into canonical units (`unit.py`) and returns `(applied_count, rejected)` so a farmer's unusable answer (e.g. "60 bags" — not a real weight unit) gets fed back into the *next* turn's prompt instead of silently dropped.
  - `qualification.py` — decides DECLINE / NEGOTIATE / FORWARD / INCOMPLETE against reference data (`refdata.py`, `refdata.sample.yml`).
  - `prompt.py` — builds the system prompt per channel (`voice` / `messaging`): reference data, outstanding low-confidence fields, rejected-field callouts, and the reached verdict, all rendered into one template.
  - `validation.py` — what's required per crop, what's still missing, what's known but unconfirmed.
- **Voice pipeline** (`services/voice/`, `routers/voice.py`) — real phone calls via Twilio Media Streams + [pipecat](https://github.com/pipecat-ai/pipecat), decoupled from procurement specifics by dependency injection (`run_conversation_pipeline` takes the conversation engine and state builder as parameters, so another domain could reuse the same pipeline later):
  - `provider.py` — builds the Sarvam STT/TTS services and Silero VAD for one call.
  - `orchestrator.py` — wires transport → STT → `ConversationBridge` (turns transcriptions into `conversation()` calls) → TTS → transport into a pipecat `Pipeline`, handling both inbound and outbound call direction.
  - `language.py` — `VoiceLanguage`, a provider-agnostic enum wrapping pipecat's own `Language` values (not raw Sarvam wire-format strings), so the configured `VOICE_LANGUAGE` also drives *what language the LLM replies in*, not just TTS pronunciation.
  - `routers/voice.py` — the Twilio webhook endpoints (`/voice/incoming`, `/voice/outgoing`) returning TwiML that opens a `<Stream>` back to `/voice/stream`, and the `websocket` route that starts the pipeline per call.
- **Structured JSON logging** (`utils/logging/`) — every log line is a single JSON object with per-request context (`trace_id`, `path`, `method`, ...) auto-attached via a `ContextVar`. The *same* formatter runs in every environment — dev sees exactly the same fields production would, just printed to stdout instead of shipped to a log backend.
- **Async Postgres session** (`utils/storage/db.py`) — a SQLAlchemy async engine + session factory; `DBSession` is a FastAPI `Annotated[AsyncSession, Depends(get_db)]` dependency. Not yet consumed by any route — infrastructure in place ahead of actual persistence logic.
- **Optional Redis cache** (`utils/storage/redis.py`) — safe no-op pattern: `redis` is never `None`, it's a stand-in object when `REDIS_URL` is unset, so callers never need to check before calling `redis.get(...)`/`redis.set(...)`. `REDIS_ENABLED` distinguishes "disabled" from a real result where that matters (e.g. health checks).
- **OpenLLMetry / OpenTelemetry tracing** (`utils/logging/tracing.py`) — built on `traceloop-sdk`, which bundles both LLM-aware instrumentation (rich spans for OpenAI calls: prompt, tokens, cost) and generic service instrumentation (Redis, HTTP, SQL). Required — `TRACELOOP_API_ENDPOINT` has no default, so the app won't boot without an OTLP endpoint configured (see [Tracing locally](#tracing-locally)). FastAPI itself is instrumented separately via `FastAPIInstrumentor` (the one thing `traceloop-sdk` doesn't bundle).
- **LLM client with retries** (`utils/llm/client.py`) — a lazy `AsyncOpenAI` singleton behind `get_llm_response()`, which retries transient/rate-limit/empty-parse failures with backoff and raises `LLMCallFailed` once retries are exhausted. Generic over the expected response model (`get_llm_response[T: BaseModel](...) -> T | ParsedChatCompletionMessage[T]`), so callers get back their own typed model, not a loosely-typed blob. This is what `services/agent.py` calls.
- **Test suite** (`tests/`, pytest) — mirrors `services/` (including `services/voice/`), `routers/`, `utils/`, and the top-level `app.py`/`config.py`, one-to-one; covers extraction/validation edge cases, qualification bands, prompt rendering, the Twilio webhook/websocket routes, and the full `conversation()` turn engine and `ConversationBridge`, all with a mocked LLM/transport.
- **Simulated-caller eval harness** (`evals/`, `tests/evals/`) — drives the *real* `ConversationBridge` (same object production voice calls use) with synthetic text turns instead of real audio/STT/TTS, so both modes below exercise the orchestrator layer, not just `conversation()` in isolation:
  - `evals/driver.py` — the shared mechanics (`run_call()`): builds one `ConversationBridge`, feeds it turns, captures its `TextFrame`/`EndFrame` output, returns the final `ConversationState` + transcript. The source of "the next farmer line" is pluggable (`Caller` protocol) — a human typing (`HumanCaller`) or an LLM playing a persona (`PersonaCaller`).
  - `evals/harness.py` — `python -m evals.harness` / `make harness`: the keyboard-driven mode, you type as the farmer. `/state` dumps the claimed record and verdict anytime, `/quit` exits. Calls the real OpenAI API.
  - `evals/scenarios.py` — a handful of reusable personas (impatient, skeptical, confused-first-timer, straightforward) and a `SCENARIOS` list pairing each with a goal (the ground-truth facts) and a `check(state)` assertion against the final `ConversationState` — happy paths, crop/grade confirmation detours, and DECLINE/FORWARD outcomes.
  - `tests/evals/scenarios.py` — a pytest wrapper that replays every `SCENARIOS` entry through `PersonaCaller`/`run_call()` and asserts its `check`. Real, non-deterministic, costs real money — kept out of `make test`/CI via `pyproject.toml`'s `norecursedirs`, run explicitly with `make eval` (or `make eval scenario=<name>` for one).
- **Type checking** (`pyright`, `make typecheck`) — `typeCheckingMode = "standard"` in `pyproject.toml`'s `[tool.pyright]`. A couple of known false positives (pydantic-settings' runtime-only required fields, a pipecat stub gap on `vad_analyzer`) are suppressed inline with `# pyright: ignore[...]` and a one-line reason rather than loosened globally.
- **Ruff** (`pyproject.toml`) for lint + format — configured to match this codebase's existing style (2-space indent, single quotes), not Ruff's Black-compatible defaults.

---

## Project structure

```
agproc/
├── app.py                    # FastAPI factory: lifespan, health routes, trace middleware
├── config.py                  # typed settings (pydantic-settings)
├── main.py                     # `from app import app` — entrypoint for `fastapi deploy`/`fastapi run`
├── routers/
│   └── voice.py                # Twilio webhooks (/voice/incoming, /voice/outgoing) + the call websocket
├── services/                    # 
│   ├── agent.py                    # conversation() — one turn: extract, update, qualify, respond
│   ├── contract.py                  # LLM structured-output contract
│   ├── schema.py                     # internal record/state types
│   ├── extraction.py                  # validate + apply extracted fields, canonicalize units
│   ├── unit.py                         # weight/price unit conversion (kg, tonne -> quintal)
│   ├── qualification.py                # DECLINE / NEGOTIATE / FORWARD / INCOMPLETE logic
│   ├── validation.py                    # required / missing / unconfirmed fields per crop
│   ├── prompt.py                         # per-channel system prompt template + renderers
│   ├── refdata.py                         # loads refdata.yml, falls back to refdata.sample.yml
│   ├── refdata.sample.yml                  # example crop reference data (prices, grades, margins)
│   ├── tools.py                             # tool-calling definitions (currently empty)
│   ├── voice/                                # pipecat voice pipeline (Twilio <-> Sarvam STT/TTS)
│   │   ├── orchestrator.py                     # wires transport/STT/TTS into a pipecat Pipeline
│   │   ├── provider.py                          # builds Sarvam STT/TTS + Silero VAD per call
│   │   └── language.py                           # VoiceLanguage enum (pipecat Language, not raw Sarvam codes)
│   └── __init__.py                          # re-exports the package's public API
├── evals/                        # simulated-caller eval harness
│   ├── harness.py                  # python -m evals.harness / make harness — keyboard mode
│   ├── driver.py                    # run_call() — shared ConversationBridge-driving loop
│   └── scenarios.py                  # personas + SCENARIOS, replayed by tests/evals/scenarios.py
├── tests/                       # pytest suite, mirrors services/, routers/, utils/, app.py, config.py
│   ├── routers/
│   ├── services/
│   │   └── voice/
│   ├── utils/
│   └── evals/
│       └── scenarios.py            # pytest wrapper for evals/scenarios.py's SCENARIOS (make eval)
├── utils/
│   ├── llm/
│   │   └── client.py             # AsyncOpenAI singleton + get_llm_response() with retry/backoff
│   ├── storage/
│   │   ├── db.py                  # async SQLAlchemy engine/session, DBSession dependency
│   │   └── redis.py                # shared async Redis pool, no-op when REDIS_URL unset
│   └── logging/
│       ├── __init__.py             # JSON logging, per-request context binding
│       └── tracing.py               # OpenLLMetry/OTel init, no-op when unconfigured
├── pyproject.toml             # Ruff lint/format config, pytest config, pyright config
├── makefile                    # install / dev / lint / lint-fix / format / typecheck / test / harness / eval
├── requirements.txt
└── .env.example
```

---

## Getting started

### Prerequisites
- Python 3.12+
- **Required**: a running Postgres instance, an OTLP-speaking tracing backend (see
  [Tracing locally](#tracing-locally)), an OpenAI API key, a Sarvam API key (STT/TTS), and a
  Twilio account SID + auth token — the app won't boot without all of these configured.
- Optional: Redis.
- To actually receive/place phone calls locally (not needed for the harness or tests): `ngrok`
  (or any tunnel) to expose the local server to Twilio's webhooks — see
  [Voice calls locally](#voice-calls-locally).

### Setup
```bash
git clone <your-repo-url>
cd agproc

python -m venv venv
source venv/bin/activate
make install          # pip install -r requirements.txt

cp .env.example .env  # then point DATABASE_URL / TRACELOOP_API_ENDPOINT / OPENAI_API_KEY at something real
```

### Running
```bash
make dev              # uvicorn app:app --port 5000 --reload
```
- `GET /api/health` — liveness probe.
- `GET /api/health/ready` — readiness probe; reports Redis + database status, 503s while draining on shutdown.
- Interactive docs (dev only): http://localhost:5000/docs

### Trying the conversation agent by hand
```bash
make harness
```
Prompts for inbound vs. outbound at startup, then type as the farmer; `/state` dumps the claimed
record and verdict at any point, `/quit` exits. Drives the real `ConversationBridge` (the same
object `services/voice/orchestrator.py` uses for live calls), so this exercises the orchestrator
layer, not just `conversation()` in isolation. Calls the real OpenAI API (no mocking), so it needs
`OPENAI_API_KEY` set. Pass `channel='messaging'` to `conversation()` directly to exercise that
channel instead — the bridge itself is voice-only.

### Replaying simulated-caller scenarios
```bash
make eval                           # all scenarios in evals/scenarios.py
make eval scenario=forward_standing_crop  # just one (substring match)
```
Each scenario drives the same `ConversationBridge` as the harness above, but with an LLM playing
the farmer persona instead of a human, then asserts an outcome (verdict, a claimed field, an offer
made) against the final state. Also calls the real OpenAI API — not run as part of `make test`/CI.

### Testing
```bash
make test                                    # pytest (tests/evals/ excluded — see above)
make test file=tests/services/agent.py       # one file
make test file=tests/services/agent.py func=test_turn_applies_extracted_updates  # one test
```

### Linting / formatting / type checking
```bash
make lint        # ruff check .
make lint-fix    # ruff check . --fix
make format      # ruff format .
make typecheck   # pyright
```

---

## Environment variables

See [`.env.example`](.env.example) / [`config.py`](config.py).

| Variable | Purpose |
|---|---|
| `APP_ENV` | `DEVELOPMENT` / `STAGING` / `PRODUCTION` (default `DEVELOPMENT`) |
| `LOG_LEVEL` | stdlib logging level (default `INFO`) |
| `REDIS_URL` | enables the shared Redis pool; unset = safe no-op, app runs cache-less |
| `DATABASE_URL` | **required** — Postgres connection string (`postgresql+asyncpg://...`); no fallback, app won't boot without it |
| `TRACELOOP_API_ENDPOINT` | **required** — OTLP HTTP endpoint for OpenLLMetry/OTel tracing (points at the shared `hi-ma-ns-hu/observability` stack's Tempo); no fallback, app won't boot without it |
| `OPENAI_API_KEY` | **required** — used by `utils/llm/client.py`'s `AsyncOpenAI` client; no fallback, app won't boot without it |
| `PROCUREMENT_MODEL` | OpenAI model used for conversation turns (default `gpt-4o`) |
| `SARVAM_API_KEY` | **required** — Sarvam STT/TTS, used by `services/voice/provider.py`; no fallback, app won't boot without it |
| `STT_MODEL` | Sarvam STT model (default `saaras:v3`) |
| `TTS_MODEL` | Sarvam TTS model (default `bulbul:v3`) |
| `VOICE_LANGUAGE` | BCP-47-style code (e.g. `hi-IN`) controlling both Sarvam STT/TTS language and which language the LLM replies in on voice calls (default `hi-IN`); see `services/voice/language.py`'s `VoiceLanguage` for the supported set |
| `TWILIO_ACCOUNT_SID` / `TWILIO_AUTH_TOKEN` | **required** — used by `routers/voice.py`'s Twilio webhooks and the call serializer; no fallback, app won't boot without them |
| `CURRENCY` | currency symbol used in prompts and price rendering (default `₹`) |
| `WEIGHT` | canonical weight unit quantity/price get converted to (default `quintal`) |

---

## Reference data

`services/refdata.py` loads `services/refdata.yml` if it exists, otherwise falls back to the
committed `services/refdata.sample.yml`. `refdata.yml` is gitignored — that's where real crop
prices, grades, and per-crop margins/minimums go; the sample file is just enough (`wheat`,
`onion`) to run the harness and tests without real business data.

---

## Tracing locally

Tracing needs a backend to actually look at — a raw OTLP export isn't human-readable. This repo
no longer runs a standalone local backend (the old approach was a single Jaeger binary, in-memory,
traces-only) — instead it points at the shared **`hi-ma-ns-hu/observability`** stack (Docker
Compose: Prometheus, Loki, Tempo, Grafana, Alloy), which is meant to be reused across all ag*
projects, not just this one:

1. Clone `hi-ma-ns-hu/observability` as a sibling directory, add a `.env` with
   `GRAFANA_ADMIN_PASSWORD` set, and run `docker compose up -d` there (see that repo's own README).
   It's meant to run persistently, independent of this app's own dev sessions.
2. Set `TRACELOOP_API_ENDPOINT=http://localhost:4318` in `.env` (already the default there) —
   Tempo accepts OTLP directly on that port.
3. Run the app, hit a route or drive a call, then open http://localhost:3000 (Grafana), search
   Explore → Tempo for the `agproc` service.

Notes:
- Data is persisted (14-day retention) and also accepts
  metrics and logs, not just traces — see that repo's README for `TRACELOOP_METRICS_ENDPOINT` and
  the log-shipping setup, both still pending on this app's side (tracked under issue #24).
- The same `TRACELOOP_API_ENDPOINT` mechanism works against any OTLP-compatible backend — swapping
  backends is just an env var change, no code changes.

---

## Voice calls locally

Twilio needs a public HTTPS URL to reach your local server for both the incoming-call webhook
and the Media Stream websocket, so a tunnel is required even for local testing:

1. Run the app (`make dev`) and a tunnel against the same port, e.g. `ngrok http 5000`.
2. Point the TwiML in `routers/voice.py` (`/voice/incoming`, `/voice/outgoing`) at that tunnel's
   `wss://` URL for the `<Stream>` — update it each time the tunnel restarts, since a free ngrok
   URL changes on every restart.
3. For an **inbound** test call: configure the Twilio phone number's "A call comes in" webhook to
   `https://<tunnel>/api/voice/incoming`, then call that number.
4. For an **outbound** test call: use the Twilio REST client to place a call with
   `url='https://<tunnel>/api/voice/outgoing'` (see `client.calls.create(...)` in the Twilio docs)
   — `routers/voice.py`'s websocket route reads the `direction` custom parameter to tell
   `services/agent.py`'s `conversation()` whether the agent or the farmer speaks first.

---

## Deferred on purpose

A few things were deliberately left out rather than half-configured — add them when there's
actual code that needs them, not before:

- **Messaging channel routes** — the `voice` channel is wired end-to-end (`routers/voice.py`,
  Twilio + pipecat); `messaging` only exists as a code path in `services/prompt.py`'s
  `CHANNEL_CONTEXT` and isn't connected to any actual messaging provider (WhatsApp, SMS, ...) yet.
  `evals/harness.py` currently only drives the `voice` channel too, though `conversation()` itself
  already accepts `channel='messaging'`.
