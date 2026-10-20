# AZ Sentinel V2.0 Developer — Architecture

**Naming:** "AZ Sentinel" is the platform. "PhaseLock" names the internal
mesh-dynamics stabilization subsystem only. Everything else from the old
`phase-lock-*` naming is retired.

## Components

```
┌─────────────────────────────────────────────────────────────────┐
│                         React GUI (frontend/)                     │
│  8 interfaces: Dashboard, DriftLab, StabilizeConsole, Benchmark,  │
│  Integrations, Governance, Calibration, Deploy                    │
└──────────────┬──────────────────────────────────────────────────┘
               │ HTTP JSON, X-API-Key (same-origin; nginx proxies /v1)
               ▼
┌─────────────────────────────────────────────────────────────────┐
│                    FastAPI gateway (gateway/)                     │
│  /v1/stabilize  metric-window drift scoring (real Rust engine)   │
│  /v1/generation/stabilize  full model pipeline: adapter → drift  │
│      → EXECUTED corrective actions → re-evaluation → response     │
│  /v1/generation/adapters  server-side adapter configuration status│
│  /v1/feedback   feedback persistence (Phase 4 store)             │
│  /v1/baseline/reset  forget a tenant's learned reference baseline │
│  /v1/telemetry  JSON or Prometheus                                │
└──┬──────────────┬──────────────┬───────────────┬─────────────────┘
   │              │              │               │
   ▼              ▼              ▼               ▼
┌────────┐  ┌──────────┐  ┌────────────┐  ┌───────────────┐
│ Rust   │  │Adapters  │  │ Multi-     │  │ Persistence   │
│ engine │  │openai /  │  │ tenant     │  │ SQLite (dev)  │
│ az_    │  │gemini /  │  │ auth v2:   │  │ PostgreSQL    │
│ sentinel│ │ollama /  │  │ per-tenant │  │ (prod, env-   │
│ _core  │  │http / rag│  │ scrypt API │  │ selectable)   │
│ (PyO3) │  │ wrappers │  │ keys, RBAC │  │ feedback,     │
│        │  │          │  │ roles 1-3  │  │ baselines,    │
└────────┘  └──────────┘  └────────────┘  │ calibration,  │
                                          │ predictions,  │
                                          │ audit         │
                                          └───────────────┘
```

## The Rust engine (rust/)

`EngineState` holds a 24-D stabilized state vector, a simplicial mesh
(nx×ny vertices, triangulated faces, edge set) with per-field reaction-
diffusion dynamics, a frozen-then-learned reference baseline, and a set of
topology-derived diagnostics (euler characteristic, genus, β₀/β₁, stress,
energy, surgery rate).

Scoring path per `stabilize()` call:
1. Clean input (NaN/Inf → 0.0), compute 24-D target anchors.
2. `steps = window_len.clamp(24, 220)` mesh steps; `couple_mesh_to_data`
   weights edges from input autocorrelation; adaptive surgery mutates
   topology by local innovation.
3. `baseline_drift` from the reference baseline: max of level shift,
   scale shift, bias-corrected PSI (8 bins), embedding shift — all careful
   textbook statistics.
4. `drift_score = baseline_weight · baseline_drift + hrm_weight · hrm_score`,
   where `hrm_weight = 0.35 + 0.15 · mesh_coherence`.

Measured reality (Phase 7, release build): detection is driven by step 3.
The HRM blend compresses the clean/drift margin — it neither catches what
the statistics miss nor misses what they catch. **The mesh is an
experimental toggle; statistics are the production path** until a benchmark
shows otherwise.

## The cascade (gateway/core/cascade.py)

Cheap tier first, expensive engine on escalation only:
`fast_score = max(level, scale, tanh(psi/0.25))` — a bit-faithful port of
the engine's own baseline (parity vs Rust: ≤3.5e-17). Commit green if
≤0.30, red if ≥0.60; otherwise run the engine once. Measured: 100% decision
agreement with the always-on engine, 6% escalation, 0.12 ms per committed
window vs 72 ms always-on.

## Data flow for generation stabilization

Input → Validation → Monitoring (adapter completion) → Drift Detection
(text → byte features → engine) → Risk Evaluation → Corrective Action
(bounded: retry / fallback-model / retrieve-more-context / rerank-documents /
clamp; max 3 per request, no repeats) → Re-evaluation (stops at green) →
Response with full audit trail. Every action records latency, cost, and a
rollback note. Provider secrets come from server env only — never the request.

## Multi-tenancy

Per-tenant engine instances (state never crosses tenants), per-tenant
scrypt API keys (`azs_` plaintext shown once), roles VIEWER < OPERATOR <
ADMIN, rotation with grace period, revocation, tenant-scoped key listing and
audit log. Negative authorization tests: 17, all passing.
