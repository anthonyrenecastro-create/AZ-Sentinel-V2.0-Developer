# Security & Limitations

## Security posture (verified)

- Authentication fails closed: empty API key → 401 (17 negative authz tests).
- Multi-tenant isolation: per-tenant scrypt API keys, roles
  VIEWER(1) < OPERATOR(2) < ADMIN(3), timing-safe key comparison,
  expiry + revocation checks, key rotation with grace period.
- Cross-tenant key listing returns 403; audit log records key lifecycle
  events without ever storing plaintext key material.
- Pipeline guards: per-request action budget (default 3, no repeats),
  adapter retries capped (≤2), bounded retries with exponential backoff and
  temperature decay, circuit breaker on drift-spike streaks.
- Privacy: prompts/completions are NOT logged by default
  (`log_prompts`/`log_completions` default OFF and are explicit opt-ins).
- Input validation: metric window length caps, prompt length caps, payload
  size limits enforced before any compute.
- Provider secrets (OpenAI/Gemini/HTTP adapter keys) live in server env;
  the request channel can select a provider but can never set an endpoint
  or supply a key. `/v1/generation/adapters` exposes configured/not only.

## Limitations — what this build does NOT do (as of 2026-10-19)

1. **The HRM mesh is not a proven improvement.** Phase 7 measured a perfect
   detection tie with statistics and worse score separation. The mesh is an
   experimental toggle; the production path is the statistics.
2. **Engine latency ~71 ms/window (release build).** Classical detectors are
   ~700× faster. The cascade contains median latency to ~0.12 ms for
   clear-cut windows; worst-case stays at the engine cost.
3. **Benchmarks are synthetic only** (Gaussian / AR(1)). No real-world
   stream, no measured detection delay, no intervention-outcome study yet.
4. **No hallucination elimination claim.** The pipeline measures drift,
   executes bounded interventions, and records outcomes. Unsupported-claim
   rates are the metric to watch; the data to compute them is recorded.
5. **PostgreSQL store is code-complete but not live-verified here** (no PG
   server on the build VM; CI runs the live round-trip). SQLite is the
   default and is live-verified.
6. **Tenant key store is in-memory** (`TenantStore`); the PG schema for
   `api_keys`/`audit_log` is migrated and ready, but keys are lost on
   restart. Wire the PG tenant store before any multi-tenant pilot.
7. **Calibration approval is API-external.** High-impact calibration changes
   require `approved_by`, but there is no HTTP route for key provisioning,
   calibration approval, or audit viewing yet — these live in Python today.
8. **Live provider call not exercised in this environment** (no Ollama
   running locally, no API keys configured). The adapter framework, pipeline
   execution, and HTTP wiring are tested; run a local Ollama to close this.
9. **No claim about external integrations beyond tested surfaces.** RAG
   re-ranking uses term-overlap + score weighting; LangChain/LlamaIndex
   examples are example code, not verified integrations.

## What would still be needed for a production pilot

A security review of the FastAPI surface, TLS termination, secret-manager
integration (keys are env today), the PG tenant store wired, rate limiting
at the gateway (quotas are designed, not enforced), and real-stream
benchmarks with detection-delay measurement.
