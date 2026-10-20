import { useEffect, useState } from 'react';
import { api, type HealthResponse } from '../api/client';
import { Card, Loading, ErrorBox, Stat } from '../components/ui';

/** Page 8 — Deployment and System Health. */
export default function Deploy() {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [prom, setProm] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    (async () => {
      try {
        const [h, p] = await Promise.all([api.health(), api.telemetryPrometheus()]);
        setHealth(h);
        setProm(p);
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      } finally {
        setLoading(false);
      }
    })();
  }, []);

  if (loading) return <Loading label="Checking system health…" />;

  return (
    <div className="space-y-4">
      <h2 className="text-xl font-bold text-slate-900 dark:text-slate-100">Deployment &amp; System Health</h2>
      {error && <ErrorBox error={error} />}

      <div className="grid grid-cols-2 gap-3 md:grid-cols-3">
        <Card title="Gateway status">
          <div className="flex items-center gap-2">
            <span className={`h-3 w-3 rounded-full ${health?.status === 'ok' ? 'bg-emerald-500' : 'bg-red-500'}`} />
            <span className="font-semibold">{health?.status ?? 'unreachable'}</span>
          </div>
        </Card>
        <Stat label="Health endpoint" value={health ? 'live' : 'down'} sub="GET /v1/health" />
        <Stat label="Telemetry" value={prom ? 'live' : 'down'} sub="GET /v1/telemetry (JSON + Prometheus)" />
      </div>

      <Card title="Deployment assets in the repo">
        <ul className="list-disc space-y-1 pl-5 text-sm text-slate-600 dark:text-slate-400">
          <li>
            <strong>Dockerfile</strong> — multi-stage build (Rust engine via maturin, then FastAPI gateway).
          </li>
          <li>
            <strong>docker-compose.yml</strong> — local stack: gateway on port 8000, healthcheck wired.
          </li>
          <li>
            <strong>helm/az-sentinel-gateway</strong> — Kubernetes chart (deployment + service) with resource limits and probes.
          </li>
          <li>
            <strong>.env.example</strong> — GATEWAY_API_KEY, ALLOW_INSECURE_NO_AUTH, MAX_TENANTS, telemetry knobs.
          </li>
          <li>
            Local development needs no paid cloud: engine tests run offline against the compiled Rust extension; the Ollama adapter provides a keyless model path.
          </li>
        </ul>
      </Card>

      <Card title="Raw health response">
        <pre className="overflow-x-auto rounded bg-slate-50 p-3 font-mono text-xs dark:bg-slate-900">
          {health ? JSON.stringify(health, null, 2) : 'No response'}
        </pre>
      </Card>

      <Card title="Prometheus metrics (live scrape)">
        <pre className="max-h-80 overflow-auto rounded bg-slate-50 p-3 font-mono text-xs dark:bg-slate-900">{prom || 'No metrics returned'}</pre>
      </Card>

      <Card title="Known limits">
        <ul className="list-disc space-y-1 pl-5 text-sm text-slate-600 dark:text-slate-400">
          <li>Gateway telemetry is in-memory; Phase 8 adds PostgreSQL persistence, migrations, and Redis where async requires it.</li>
          <li>Production readiness needs a security review and real deployment evidence (Phase 10) — a pilot is not production.</li>
        </ul>
      </Card>
    </div>
  );
}
