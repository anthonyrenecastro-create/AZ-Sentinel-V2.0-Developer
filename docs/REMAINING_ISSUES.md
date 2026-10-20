# Remaining Issues — prioritized (2026-10-19)

## P0 — before any external pilot

1. **Wire the PG tenant store.** `TenantStore` keys are in-memory; restart
   loses every issued key. The `api_keys`/`audit_log` schema is migrated;
   implement the persistent twin with the same API.
2. **HTTP surface for governance.** No HTTP routes exist for tenant key
   provisioning, calibration approval, or audit viewing. Calibration changes
   today are Python-API only.
3. **Rate limiting / quotas.** Tenant limits exist (MAX_TENANTS) and action
   budgets are enforced, but there are no per-tenant request quotas at the
   gateway. A misbehaving tenant can saturate engine compute (~71 ms/window).
4. **Live provider verification.** Run one real end-to-end generation call
   (Ollama locally, or a provider key via env) through
   `/v1/generation/stabilize` and record it. All adapter code is tested at
   the seam; the live call is unverified in this environment.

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
