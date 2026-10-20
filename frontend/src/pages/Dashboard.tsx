import { useCallback, useEffect, useState } from 'react';
import { api, type TelemetrySnapshot, type HealthResponse } from '../api/client';
import { Card, Stat, Loading, ErrorBox } from '../components/ui';

/** Page 1 — Command Dashboard. All numbers come from /v1/health and /v1/telemetry. */
export default function Dashboard() {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [telemetry, setTelemetry] = useState<TelemetrySnapshot | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [h, t] = await Promise.all([api.health(), api.telemetry()]);
      setHealth(h);
      setTelemetry(t);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh();
    const id = setInterval(refresh, 15000); // live refresh every 15s
    return () => clearInterval(id);
  }, [refresh]);

  if (loading && !telemetry) return <Loading label="Connecting to gateway…" />;
  if (error && !telemetry) {
    return (
      <div>
        <ErrorBox error={`Cannot reach gateway: ${error}`} />
        <button onClick={refresh} className="mt-4 rounded bg-sky-600 px-4 py-2 text-white">Retry</button>
      </div>
    );
  }

  const successRate =
    telemetry && telemetry.requests_total > 0
      ? ((telemetry.stabilize_success_total / telemetry.requests_total) * 100).toFixed(1)
      : '—';

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h2 className="text-xl font-bold text-slate-900 dark:text-slate-100">Command Dashboard</h2>
        <button onClick={refresh} className="rounded bg-slate-200 px-3 py-1 text-sm dark:bg-slate-700">
          Refresh
        </button>
      </div>

      {error && <ErrorBox error={error} />}

      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Card title="Gateway">
          <div className="flex items-center gap-2">
            <span className={`h-3 w-3 rounded-full ${health?.status === 'ok' ? 'bg-emerald-500' : 'bg-red-500'}`} />
            <span className="font-semibold">{health?.status ?? 'unknown'}</span>
          </div>
        </Card>
        <Stat label="Total requests" value={telemetry?.requests_total ?? 0} />
        <Stat label="Success rate" value={`${successRate}%`} sub={`${telemetry?.stabilize_success_total ?? 0} ok / ${telemetry?.stabilize_error_total ?? 0} err`} />
        <Stat label="P95 latency" value={`${(telemetry?.p95_latency_ms ?? 0).toFixed(0)}ms`} />
      </div>

      <div className="grid grid-cols-2 gap-3 md:grid-cols-3">
        <Stat label="Drift incidents flagged" value={telemetry?.drift_incidents_prevented ?? 0} sub="red-risk detections" />
        <Stat label="Feedback records" value={telemetry?.feedback_total ?? 0} sub="human/auto outcomes" />
        <Stat label="False positives" value={telemetry?.false_positive_total ?? 0} sub="from feedback" />
      </div>

      <Card title="About these numbers">
        <p className="text-sm text-slate-600 dark:text-slate-400">
          Every figure on this page is read live from the gateway's <code>/v1/health</code> and{' '}
          <code>/v1/telemetry</code> endpoints. Gateway telemetry is in-memory (Phase 8 adds
          persistent storage) — counters reset on restart.
        </p>
      </Card>
    </div>
  );
}
