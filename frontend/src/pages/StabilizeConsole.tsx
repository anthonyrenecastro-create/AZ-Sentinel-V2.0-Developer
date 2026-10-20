import { useState } from 'react';
import { api, type StabilizeResponse } from '../api/client';
import { Card, Loading, ErrorBox, RiskBadge, DriftBar } from '../components/ui';

function mulberry32(seed: number) {
  return function () {
    let t = (seed += 0x6d2b79f5);
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** Page 3 — Stabilization Console. Drives /v1/stabilize end-to-end. */
export default function StabilizeConsole() {
  const [tenant, setTenant] = useState('console');
  const [input, setInput] = useState('1.0, 1.1, 0.9, 1.2, 1.0, 1.05, 0.95, 1.1, 1.0, 1.0, 1.2, 0.9');
  const [result, setResult] = useState<StabilizeResponse | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [log, setLog] = useState<string[]>([]);

  const append = (msg: string) => setLog((l) => [`[${new Date().toLocaleTimeString()}] ${msg}`, ...l].slice(0, 30));

  const runStabilize = async () => {
    setLoading(true);
    setError('');
    try {
      const window = input.split(/[,\s]+/).map(Number).filter((n) => Number.isFinite(n));
      if (window.length < 4) throw new Error('Provide at least 4 numeric values.');
      append(`Input → validating ${window.length} values for tenant "${tenant}"`);
      const res = await api.stabilize(window, tenant);
      setResult(res);
      append(`Monitoring → engine returned drift=${res.drift_score.toFixed(3)}`);
      append(`Risk evaluation → ${res.risk_level.toUpperCase()}`);
      if (res.actions.length) {
        append(`Corrective actions (policy) → ${res.actions.join(', ')}`);
      } else {
        append('Corrective actions → none required (green)');
      }
      append(`Response → stabilized vector (${res.stabilized_vector.length}D) ready`);
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      setError(msg);
      append(`ERROR → ${msg}`);
    } finally {
      setLoading(false);
    }
  };

  const resetBaseline = async () => {
    try {
      await api.resetBaseline(tenant);
      append(`Baseline reset for tenant "${tenant}" — engine will re-learn on next windows`);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const genShifted = () => {
    const rng = mulberry32(Date.now() % 100000);
    const vals = Array.from({ length: 24 }, () => (2.5 + (rng() - 0.5)).toFixed(3));
    setInput(vals.join(', '));
  };

  return (
    <div className="space-y-4">
      <h2 className="text-xl font-bold text-slate-900 dark:text-slate-100">Stabilization Console</h2>

      <Card title="Run the stabilization pipeline">
        <div className="grid gap-3 md:grid-cols-2">
          <label className="text-sm font-medium text-slate-700 dark:text-slate-300">
            Tenant
            <input
              value={tenant}
              onChange={(e) => setTenant(e.target.value)}
              className="mt-1 block w-full rounded border border-slate-300 p-2 font-mono text-sm dark:border-slate-600 dark:bg-slate-900"
            />
          </label>
          <div className="flex items-end gap-2">
            <button onClick={genShifted} className="rounded bg-slate-600 px-3 py-2 text-sm text-white">
              Generate shifted sample
            </button>
            <button onClick={resetBaseline} className="rounded bg-amber-600 px-3 py-2 text-sm text-white">
              Reset baseline
            </button>
          </div>
        </div>
        <label className="mt-3 block text-sm font-medium text-slate-700 dark:text-slate-300">
          Metric window (comma separated)
          <textarea
            value={input}
            onChange={(e) => setInput(e.target.value)}
            rows={3}
            className="mt-1 block w-full rounded border border-slate-300 p-2 font-mono text-xs dark:border-slate-600 dark:bg-slate-900"
          />
        </label>
        <button onClick={runStabilize} disabled={loading} className="mt-3 rounded bg-sky-600 px-4 py-2 text-white disabled:opacity-50">
          Run stabilization
        </button>
      </Card>

      {loading && <Loading label="Stabilizing…" />}
      {error && <ErrorBox error={error} />}

      {result && (
        <Card title="Result">
          <div className="mb-3 flex items-center gap-3">
            <RiskBadge level={result.risk_level} />
            <DriftBar score={result.drift_score} />
          </div>
          <div className="text-sm">
            <strong>Suggested corrective actions</strong> (policy engine):{' '}
            {result.actions.length ? result.actions.join(', ') : 'none'}
          </div>
          <p className="mt-2 text-xs text-slate-500">
            Executable actions (retry, fallback, re-rank) run server-side through the stabilization
            pipeline module when a model adapter is configured. The gateway's HTTP surface reports
            the policy decision; the pipeline executes it.
          </p>
        </Card>
      )}

      <Card title="Pipeline log (this session)">
        <ul className="max-h-64 space-y-1 overflow-y-auto font-mono text-xs text-slate-600 dark:text-slate-400">
          {log.length === 0 && <li className="text-slate-400">No runs yet.</li>}
          {log.map((l, i) => (
            <li key={i}>{l}</li>
          ))}
        </ul>
      </Card>
    </div>
  );
}
