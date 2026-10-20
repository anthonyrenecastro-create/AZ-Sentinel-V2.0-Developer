import { Card } from '../components/ui';

/**
 * Page 4 — Experiment and Benchmark Laboratory.
 * Measured results, presented exactly as recorded — including corrections.
 *
 * Runs referenced:
 * - HRM ablation (30 trials, release build): benchmarks/results_release_30.json
 * - Classical comparison (same run): z-score, EWMA, CUSUM, PSI
 * - Cascade evaluation: benchmarks/results_cascade.json
 *
 * CORRECTION DISCLOSED: the first Phase 7 run was measured against a DEBUG
 * build of the Rust extension (~993 ms/window). The release build (LTO, the
 * profile configured in rust/Cargo.toml) runs ~71 ms/window. Detection
 * numbers were identical (build profile does not change the math); only
 * latency changed. All figures below are from the release build.
 */

const ABLATION = [
  { scenario: 'Control (no drift)', full: 0.139, stats: 0.033, detFull: '0%', detStats: '0%', kind: 'false alarms' },
  { scenario: 'Level shift (+2σ)', full: 0.723, stats: 1.0, detFull: '100%', detStats: '100%', kind: 'recall' },
  { scenario: 'Scale shift (3× σ)', full: 0.761, stats: 1.0, detFull: '100%', detStats: '100%', kind: 'recall' },
  { scenario: 'Gradual shift (+0.8σ)', full: 0.696, stats: 0.915, detFull: '100%', detStats: '100%', kind: 'recall' },
  { scenario: 'AR(1) control', full: 0.194, stats: 0.115, detFull: '7%', detStats: '10%', kind: 'false alarms' },
  { scenario: 'AR(1) dynamics shift', full: 0.553, stats: 0.691, detFull: '67%', detStats: '67%', kind: 'recall' },
];

const CLASSICAL = [
  { name: 'Sentinel (full)', control: '0%', level: '100%', scale: '100%', gradual: '100%', arControl: '7%', arShift: '67%', ms: '71–91' },
  { name: 'Sentinel (stats)', control: '0%', level: '100%', scale: '100%', gradual: '100%', arControl: '10%', arShift: '67%', ms: '72–83' },
  { name: 'PSI', control: '17%', level: '100%', scale: '100%', gradual: '100%', arControl: '50%', arShift: '100%', ms: '0.20' },
  { name: 'z-score', control: '0%', level: '100%', scale: '0%', gradual: '0%', arControl: '0%', arShift: '17%', ms: '0.09' },
  { name: 'EWMA', control: '0%', level: '7%', scale: '0%', gradual: '0%', arControl: '0%', arShift: '0%', ms: '0.05' },
  { name: 'CUSUM', control: '0%', level: '0%', scale: '0%', gradual: '0%', arControl: '0%', arShift: '0%', ms: '0.09' },
];

export default function BenchmarkLab() {
  return (
    <div className="space-y-4">
      <h2 className="text-xl font-bold text-slate-900 dark:text-slate-100">Experiment &amp; Benchmark Lab</h2>

      <Card title="Detector comparison — detection rate at threshold 0.45 (release build, 30 trials)">
        <p className="mb-3 text-sm text-slate-600 dark:text-slate-400">
          Same data, same seeds for every detector. Full data in <code>benchmarks/results_release_30.json</code>;
          reproducible with <code>python -m benchmarks.run_benchmark --trials 30</code>.
        </p>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-slate-200 text-left text-xs uppercase text-slate-500 dark:border-slate-700">
                <th className="py-2">Detector</th>
                <th className="py-2 text-right">Control (FP)</th>
                <th className="py-2 text-right">Level</th>
                <th className="py-2 text-right">Scale</th>
                <th className="py-2 text-right">Gradual</th>
                <th className="py-2 text-right">AR ctl (FP)</th>
                <th className="py-2 text-right">AR shift</th>
                <th className="py-2 text-right">ms/window</th>
              </tr>
            </thead>
            <tbody>
              {CLASSICAL.map((r) => (
                <tr key={r.name} className="border-b border-slate-100 dark:border-slate-800">
                  <td className="py-2">{r.name}</td>
                  <td className="py-2 text-right font-mono">{r.control}</td>
                  <td className="py-2 text-right font-mono">{r.level}</td>
                  <td className="py-2 text-right font-mono">{r.scale}</td>
                  <td className="py-2 text-right font-mono">{r.gradual}</td>
                  <td className="py-2 text-right font-mono">{r.arControl}</td>
                  <td className="py-2 text-right font-mono">{r.arShift}</td>
                  <td className="py-2 text-right font-mono">{r.ms}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="mt-4 space-y-2 text-sm">
          <p>
            <strong>No detector dominates.</strong> Sentinel and PSI tie on iid drift. PSI wins the
            hardest scenario (AR dynamics shift, 100% vs 67%) but false-alarms on stable data (17% iid,
            50% AR control). The engine also false-alarms on stable AR data (7–10%) — just less.
          </p>
          <p>
            <strong>EWMA and CUSUM detect essentially nothing at this shared threshold</strong> (EWMA
            7% on level shift, the rest 0%) — their scores move in the right direction but stay below
            0.45. That is a calibration artifact of applying one threshold to all detectors, documented
            rather than tuned away.
          </p>
          <p>
            <strong>Latency:</strong> ~71–91 ms/window for the compiled engine (release build) vs
            0.05–0.35 ms classical — a ~700× gap. An earlier figure of ~993 ms was measured on a debug
            build and has been corrected; detection numbers were unaffected.
          </p>
        </div>
      </Card>

      <Card title="HRM ablation — full engine vs statistics-only (same run)">
        <p className="mb-3 text-sm text-slate-600 dark:text-slate-400">
          Same engine, same data, two scoring paths: <code>drift_score</code> (HRM-blended) vs{' '}
          <code>baseline_drift</code> (statistics only).
        </p>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-slate-200 text-left text-xs uppercase text-slate-500 dark:border-slate-700">
                <th className="py-2">Scenario</th>
                <th className="py-2 text-right">Mean (full)</th>
                <th className="py-2 text-right">Mean (stats)</th>
                <th className="py-2 text-right">Detection (full / stats)</th>
              </tr>
            </thead>
            <tbody>
              {ABLATION.map((r) => (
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
            <strong>Detection: tie on iid, near-tie on AR.</strong> The HRM blend neither catches what
            statistics miss nor misses what they catch. <strong>Separation: statistics win</strong> —
            the blend compresses the clean/drift margin (control 0.033 vs 0.139; level shift 1.000 vs
            0.723).
          </p>
          <div className="rounded-lg bg-amber-50 p-3 text-amber-900 dark:bg-amber-950 dark:text-amber-200">
            <strong>Standing decision:</strong> the HRM mesh is an experimental toggle; statistics are
            the production path until a benchmark shows the mesh earning its cost.
          </div>
        </div>
      </Card>

      <Card title="Cascade detector — cheap statistics first, engine on escalation (measured)">
        <p className="text-sm text-slate-600 dark:text-slate-400">
          Tier-0 Python statistics (a bit-faithful port of the engine baseline, parity verified to
          3.5e-17) commit clear-cut windows; ambiguous windows escalate to the full engine once.
          Measured against the always-on engine on the same scenarios:{' '}
          <strong>100% decision agreement</strong>, <strong>6% escalation rate</strong>, fast-path
          latency <strong>0.12 ms</strong> per committed window vs 72 ms always-on. The cascade cuts
          median latency; it does not change accuracy. Data: <code>benchmarks/results_cascade.json</code>.
        </p>
      </Card>

      <Card title="Known gaps — documented, not hidden">
        <ul className="list-disc space-y-1 pl-5 text-sm text-slate-600 dark:text-slate-400">
          <li>All benchmarks are synthetic (Gaussian / AR(1)); no real-world stream has been evaluated.</li>
          <li>Detection delay (windows from onset to alarm) is not yet measured.</li>
          <li>Intervention outcome studies (unsupported-claim rates with/without actions) not yet run — the pipeline records the data needed.</li>
          <li>EWMA/CUSUM need per-detector threshold calibration before the comparison is fully fair.</li>
        </ul>
      </Card>
    </div>
  );
}
