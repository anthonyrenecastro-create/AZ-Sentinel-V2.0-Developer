import { useState } from 'react';
import { api, type StabilizeResponse } from '../api/client';
import { Card, Loading, ErrorBox, RiskBadge, DriftBar } from '../components/ui';

/** Seeded PRNG so demo scenarios are reproducible. */
function mulberry32(seed: number) {
  return function () {
    let t = (seed += 0x6d2b79f5);
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function gauss(rng: () => number) {
  // Box-Muller
  const u = Math.max(rng(), 1e-9);
  const v = rng();
  return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v);
}

const SCENARIOS: Record<string, { label: string; gen: () => number[]; note: string }> = {
  stable: {
    label: 'Stable stream (N(0,1))',
    gen: () => {
      const rng = mulberry32(42);
      return Array.from({ length: 100 }, () => gauss(rng));
    },
    note: 'Baseline-like data. Expect a low drift score once the baseline is warm.',
  },
  level: {
    label: 'Level shift (N(2,1))',
    gen: () => {
      const rng = mulberry32(43);
      return Array.from({ length: 100 }, () => 2 + gauss(rng));
    },
    note: 'Mean shifted by +2σ. The baseline level-shift detector should fire.',
  },
  scale: {
    label: 'Scale shift (N(0,3))',
    gen: () => {
      const rng = mulberry32(44);
      return Array.from({ length: 100 }, () => 3 * gauss(rng));
    },
    note: 'Variance tripled, mean unchanged. Tests the scale-shift detector.',
  },
  ar: {
    label: 'AR(1) φ=0.7 (structured)',
    gen: () => {
      const rng = mulberry32(45);
      let x = 0;
      return Array.from({ length: 100 }, () => (x = 0.7 * x + gauss(rng)));
    },
    note: 'Autocorrelated but stationary — structured data with no distributional drift.',
  },
};

/** Page 2 — Drift Analysis Laboratory. Real calls to /v1/stabilize. */
export default function DriftLab() {
  const [scenario, setScenario] = useState('stable');
  const [custom, setCustom] = useState('');
  const [result, setResult] = useState<StabilizeResponse | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [runs, setRuns] = useState<{ scenario: string; score: number; risk: string }[]>([]);

  const run = async () => {
    setLoading(true);
    setError('');
    try {
      let window: number[];
      if (custom.trim()) {
        window = custom
          .split(/[,\s]+/)
          .map(Number)
          .filter((n) => Number.isFinite(n));
        if (window.length < 4) throw new Error('Provide at least 4 numeric values.');
      } else {
        window = SCENARIOS[scenario].gen();
      }
      const res = await api.stabilize(window, 'drift-lab');
      setResult(res);
      setRuns((r) => [{ scenario: custom ? 'custom' : scenario, score: res.drift_score, risk: res.risk_level }, ...r].slice(0, 20));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  };

  const warmUp = async () => {
    setLoading(true);
    setError('');
    try {
      // Warm the baseline with several stable windows first
      const rng = mulberry32(7);
      for (let i = 0; i < 6; i++) {
        await api.stabilize(Array.from({ length: 100 }, () => gauss(rng)), 'drift-lab');
      }
      await run();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setLoading(false);
    }
  };

  return (
    <div className="space-y-4">
      <h2 className="text-xl font-bold text-slate-900 dark:text-slate-100">Drift Analysis Laboratory</h2>

      <Card title="Test a metric window against the Rust engine">
        <label className="block text-sm font-medium text-slate-700 dark:text-slate-300">
          Scenario (clearly labeled demonstration data)
          <select
            value={scenario}
            onChange={(e) => setScenario(e.target.value)}
            className="mt-1 block w-full rounded border border-slate-300 p-2 dark:border-slate-600 dark:bg-slate-900"
          >
            {Object.entries(SCENARIOS).map(([k, v]) => (
              <option key={k} value={k}>
                {v.label}
              </option>
            ))}
          </select>
        </label>
        <p className="mt-1 text-xs text-slate-500">{SCENARIOS[scenario].note}</p>

        <label className="mt-3 block text-sm font-medium text-slate-700 dark:text-slate-300">
          Or paste your own values (comma/space separated)
          <textarea
            value={custom}
            onChange={(e) => setCustom(e.target.value)}
            rows={3}
            className="mt-1 block w-full rounded border border-slate-300 p-2 font-mono text-xs dark:border-slate-600 dark:bg-slate-900"
            placeholder="1.2, 0.8, -0.4, ..."
          />
        </label>

        <div className="mt-3 flex gap-2">
          <button onClick={warmUp} disabled={loading} className="rounded bg-sky-600 px-4 py-2 text-white disabled:opacity-50">
            Warm baseline + run
          </button>
          <button onClick={run} disabled={loading} className="rounded bg-slate-600 px-4 py-2 text-white disabled:opacity-50">
            Run once
          </button>
        </div>
        <p className="mt-2 text-xs text-slate-500">
          The engine learns a baseline from the first ~5 windows. Use "Warm baseline + run" so drift
          comparisons are against a learned reference, not warm-up noise.
        </p>
      </Card>

      {loading && <Loading label="Running engine…" />}
      {error && <ErrorBox error={error} />}

      {result && (
        <Card title="Engine output (live from /v1/stabilize)">
          <div className="mb-3 flex items-center gap-3">
            <RiskBadge level={result.risk_level} />
            <span className="text-sm text-slate-500">request {result.request_id.slice(-8)}</span>
            <span className="text-sm text-slate-500">actions: {result.actions.join(', ') || 'none'}</span>
          </div>
          <DriftBar score={result.drift_score} />
          <div className="mt-4 grid grid-cols-2 gap-2 md:grid-cols-4">
            {Object.entries(result.diagnostics ?? {})
              .filter(([k]) => ['baseline_drift', 'hrm_score', 'level_shift', 'scale_shift', 'psi', 'embedding_shift', 'mesh_coherence', 'persistent_genus', 'data_plasticity', 'genus', 'beta1'].includes(k))
              .map(([k, v]) => (
                <div key={k} className="rounded bg-slate-50 p-2 text-center dark:bg-slate-900">
                  <div className="text-[10px] uppercase tracking-wide text-slate-500">{k.replace(/_/g, ' ')}</div>
                  <div className="font-mono text-sm">{typeof v === 'number' ? v.toFixed(3) : String(v)}</div>
                </div>
              ))}
          </div>
        </Card>
      )}

      {runs.length > 0 && (
        <Card title="Run history (this session)">
          <ul className="divide-y divide-slate-200 text-sm dark:divide-slate-700">
            {runs.map((r, i) => (
              <li key={i} className="flex justify-between py-1">
                <span>{r.scenario}</span>
                <span className="font-mono">{r.score.toFixed(3)}</span>
                <RiskBadge level={r.risk} />
              </li>
            ))}
          </ul>
        </Card>
      )}
    </div>
  );
}
