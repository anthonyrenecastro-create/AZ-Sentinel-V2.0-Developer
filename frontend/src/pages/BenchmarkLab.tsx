import { Card } from '../components/ui';

/**
 * Page 4 — Experiment and Benchmark Laboratory.
 * Presents the honest HRM ablation results measured 2026-10-19.
 * These numbers came from running the real compiled Rust engine (48 evaluations).
 */

const RESULTS = [
  { scenario: 'Control (no drift)', full: 0.135, stats: 0.030, detFull: '0%', detStats: '0%', kind: 'false alarms' },
  { scenario: 'Level shift (+2σ)', full: 0.717, stats: 1.0, detFull: '100%', detStats: '100%', kind: 'recall' },
  { scenario: 'Scale shift (3× var)', full: 0.757, stats: 1.0, detFull: '100%', detStats: '100%', kind: 'recall' },
  { scenario: 'Gradual shift (+0.8σ)', full: 0.71, stats: 0.944, detFull: '100%', detStats: '100%', kind: 'recall' },
  { scenario: 'AR(1) control', full: 0.174, stats: 0.074, detFull: '0%', detStats: '0%', kind: 'false alarms' },
  { scenario: 'AR(1) dynamics shift', full: 0.509, stats: 0.62, detFull: '75%', detStats: '75%', kind: 'recall' },
];

export default function BenchmarkLab() {
  return (
    <div className="space-y-4">
      <h2 className="text-xl font-bold text-slate-900 dark:text-slate-100">Experiment &amp; Benchmark Lab</h2>

      <Card title="HRM ablation — full engine vs statistics-only (measured 2026-10-19)">
        <p className="mb-3 text-sm text-slate-600 dark:text-slate-400">
          Method: same compiled Rust engine, same data, two scoring paths from one output —{' '}
          <code>drift_score</code> (HRM-blended) vs <code>baseline_drift</code> (statistics only). 6
          scenarios × 8 trials, threshold 0.45, baseline warmed on 6 windows.
        </p>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-slate-200 text-left text-xs uppercase text-slate-500 dark:border-slate-700">
                <th className="py-2">Scenario</th>
                <th className="py-2 text-right">Full (HRM)</th>
                <th className="py-2 text-right">Stats only</th>
                <th className="py-2 text-right">Detection (full / stats)</th>
              </tr>
            </thead>
            <tbody>
              {RESULTS.map((r) => (
                <tr key={r.scenario} className="border-b border-slate-100 dark:border-slate-800">
                  <td className="py-2">{r.scenario}</td>
                  <td className="py-2 text-right font-mono">{r.full.toFixed(3)}</td>
                  <td className="py-2 text-right font-mono">{r.stats.toFixed(3)}</td>
                  <td className="py-2 text-right font-mono">
                    {r.detFull} / {r.detStats} <span className="text-slate-400">({r.kind})</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="mt-4 space-y-2 text-sm">
          <p>
            <strong>Detection rates: perfect tie.</strong> Every scenario detected identically. The
            HRM neither catches anything the statistics miss nor misses anything they catch.
          </p>
          <p>
            <strong>Score separation: statistics win.</strong> On drift, stats score higher (1.000 vs
            0.717). On clean data, stats score lower (0.030 vs 0.135). The HRM blend compresses the
            margin between clean and drift — it dampens the signal rather than sharpening it.
          </p>
          <p>
            <strong>Coherence stayed low</strong> (0.06 on iid data, 0.21 max on AR(1)) — the mesh
            barely coupled to input structure even on autocorrelated data built to favor it.
          </p>
          <div className="rounded-lg bg-amber-50 p-3 text-amber-900 dark:bg-amber-950 dark:text-amber-200">
            <strong>Interpretation:</strong> on these scenarios the HRM does not improve drift
            detection. It does not break detection either. Per the directive, HRM internals are an
            experimental toggle — statistics are the production path until a benchmark shows
            otherwise. Phase 7 adds conventional baselines (EWMA, CUSUM, z-score), more trials, and
            confidence intervals.
          </div>
        </div>
      </Card>

      <Card title="What to run next (Phase 7)">
        <ul className="list-disc space-y-1 pl-5 text-sm text-slate-600 dark:text-slate-400">
          <li>Conventional baselines: z-score, EWMA, CUSUM, embedding-distance detectors on the same scenarios.</li>
          <li>More trials (≥30) with confidence intervals on detection rates and delays.</li>
          <li>Detection delay: how many windows after onset before the score crosses 0.45.</li>
          <li>Intervention outcomes: unsupported-claim rates with and without corrective actions.</li>
          <li>All unsuccessful and inconclusive experiments documented alongside the wins.</li>
        </ul>
      </Card>
    </div>
  );
}
