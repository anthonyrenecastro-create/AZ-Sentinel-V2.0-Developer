# Remaining Issues — prioritized (2026-10-21)

## Resolved 2026-10-21

- **FastAPI/pydantic chain upgraded** (was a standing decision item): the
  informational scan's 14 starlette 0.37.2 CVE rows are cleared.
  `requirements-dev.txt` now pins fastapi 0.156.8, uvicorn 0.35.0,
  pydantic 2.14.1, starlette 1.9.0; `pip-audit -r requirements-dev.txt`
  reports "No known vulnerabilities found". Full verification after the
  upgrade: Python 67 passed / 1 skipped (live PG), Rust 6/6, frontend
  15/15 + clean production build, cascade re-run confirms the published
  numbers (0.12 ms fast path, ~72 ms always-on, 100% decision agreement,
  6% escalation).

## P0 — before any external pilot

1. **~~Wire the PG tenant store.~~ DONE 2026-10-21.** Tenant keys are now
   persistent: `PersistentTenantStore` (gateway/core/tenants.py) implements
   the exact `TenantStore` API over SQLite (`PersistentStore`) or
   PostgreSQL (`PostgresStore`), selected by `AZ_SENTINEL_DB_DSN` exactly
   like the telemetry store. Same semantics: scrypt hashes, rotation with
   grace expiry, revocation, RBAC, audit trail. Schema: api_keys/audit_log
   in migration 0001 + column backfill 0002. Verified: 22 contract tests
   against both backends (SQLite real file incl. restart-persistence,
   PG via fake harness), tenant round-trip in the live-PG CI test, all 17
   authz_negative tests still green.
2. **HTTP surface for governance.** No HTTP routes exist for tenant key
   provisioning, calibration approval, or audit viewing. Calibration changes
   today are Python-API only.
3. **Rate limiting / quotas.** Tenant limits exist (MAX_TENANTS) and action
   budgets are enforced, but there are no per-tenant request quotas at the
   gateway. A misbehaving tenant can saturate engine compute (~71 ms/window).
4. **Live provider verification (partially closed).** 2026-10-21: the full
   generation path is now verified end-to-end against a provider-conformant
   stub implementing the exact OpenAI chat-completions shape —
   `tests/test_provider_e2e.py` drives the REAL `OpenAIAdapter` (no fake at
   the create_adapter seam) through the REAL `/v1/generation/stabilize`
   route, the full pipeline, and the compiled Rust engine (2 tests pass).
   What remains is one RECORDED live call: run Ollama locally (or set
   `OPENAI_API_KEY`/`GEMINI_API_KEY` on the server), POST once to
   `/v1/generation/stabilize`, and record the result here.

## P1 — correctness / measurement debt

5. **Real-stream benchmarks.** All current numbers are synthetic. Next:
   a recorded real metric stream (or LLM output stream), detection-delay
   measurement, and per-detector threshold calibration for EWMA/CUSUM
   before quoting them again.
6. **Intervention-outcome study.** The pipeline records actions + outcomes;
   nobody has yet computed unsupported-claim rates with vs without actions.
   Until then, no efficacy claim about interventions is supportable.
7. **Engine perf: attack the step loop.** Profile shows release cost is
   dominated by per-step allocations (phi clone, two Laplacians per field
   per step, stress + surgery per step). Reuse buffers / hoist surgery to
   every K steps and re-measure before claiming an optimized figure.
8. **AR-control false alarms (engine 17%, PSI 50%).** Autocorrelated
   streams inflate all baseline statistics here. Candidate: whitening the
   window against its own lag-1 autocorrelation before baseline comparison —
   unvalidated idea, needs its own benchmark.

## P2 — polish

9. Frontend: add Oxlint/typecheck gates to CI; component tests exist (15)
   but route-level GUI tests do not.
10. Helm chart: image tag pinning + Postgres secret wiring documented;
    chart is structurally present, not cluster-verified.
11. PyO3 0.21 deprecation warnings (Bound API) — upgrade path when the
    bindings are next touched.
12. Gateway telemetry is process-local; multi-replica deployments need a
    shared metrics backend (Prometheus scrape config is the interim answer).

## Standing decisions (do not silently revisit)

- HRM mesh = experimental toggle; statistics = production path (Phase 7).
- Release-only builds for any quoted number (debug-build incident, CI comment).
- No detector figure is quoted without its trial count and CI.
