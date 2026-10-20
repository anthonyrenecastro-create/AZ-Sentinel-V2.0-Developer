# AZ Sentinel API Reference

Base URL: `http://<host>:8000`. All endpoints except `/v1/health` require the
`X-API-Key` header (or `ALLOW_INSECURE_NO_AUTH=true` in dev only).

## `POST /v1/stabilize`

Score a metric window against the tenant's learned reference baseline using
the real compiled Rust engine.

Request: `{ tenant_id, request_id, metric_window: number[≥1], text?, embedding?, metadata? }`
Response: `{ request_id, stabilized_vector[24], drift_score, risk_level
(green/yellow/red), actions, diagnostics }`.
`actions` is a policy list (pass/clamp/retry/fallback-model/human-review);
executable interventions live in `/v1/generation/stabilize` below.

## `POST /v1/generation/stabilize`

Run the full stabilization pipeline on a model generation: complete the
prompt through a server-configured adapter, measure drift on the completion,
EXECUTE bounded corrective actions (each records latency, cost, rollback
note), re-evaluate, and return the final text with a full audit trail.

Request: `{ tenant_id, request_id, adapter: "openai"|"gemini"|"ollama"|"http",
model?, prompt, system_prompt?, max_tokens?, temperature?, enable_corrective_actions? }`
Response: `{ request_id, text, drift_score, risk_level, abstained,
total_latency_ms, actions_taken[{name, success, latency_ms, cost_usd, detail}],
stages[{stage, success, latency_ms, detail}], audit }`.

Provider secrets come from server env only (`OPENAI_API_KEY`,
`OPENAI_BASE_URL`, `GEMINI_API_KEY`, `OLLAMA_BASE_URL`,
`AZ_SENTINEL_HTTP_ADAPTER_URL`, `AZ_SENTINEL_HTTP_API_KEY`). An unconfigured
provider returns **503 "not configured"** — never a fabricated completion.

## `GET /v1/generation/adapters`

Which providers are configured server-side (secrets never exposed):
`{ openai: bool, gemini: bool, ollama: bool, http: bool }`.

## `POST /v1/feedback`

Persist feedback joined against the prediction registry.

Request: `{ tenant_id, request_id, corrected: bool, correction_score: 0..1,
observed_risk_level?, metadata? }`
Response: `{ status: "accepted", request_id, feedback_id }`.

Outcome taxonomy: `correct` | `false_negative` (corrected while green) |
`partial` (unknown risk). When the request is unknown (service restarted),
the record still persists flagged `prediction_not_registered` in notes —
`drift_score` is left at 0.0 rather than invented, and the false-positive
rate math aggregates outcomes only, so the placeholder cannot corrupt it.

## `POST /v1/baseline/reset`

Forget a tenant's learned reference baseline (e.g. after an intended model
or data change). Response: `{ tenant_id, reset: bool }`.

## `GET /v1/telemetry`

`?format=json` (default): `{ status, metrics: { requests_total,
stabilize_success_total, stabilize_error_total, drift_incidents_prevented,
feedback_total, false_positive_total, p95_latency_ms } }`.
`?format=prometheus`: Prometheus exposition text.

## `GET /v1/health`

`{ status: "ok", deterministic_mode, engine_seed }`. No auth required.
