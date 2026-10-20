import { useState } from 'react';
import { api } from '../api/client';
import { Card, Loading, ErrorBox } from '../components/ui';

/** Page 7 — Calibration and Feedback. */
export default function Calibration() {
  const [tenant, setTenant] = useState('default');
  const [requestId, setRequestId] = useState('');
  const [corrected, setCorrected] = useState(true);
  const [score, setScore] = useState('0.9');
  const [observedRisk, setObservedRisk] = useState<'green' | 'yellow' | 'red'>('red');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [done, setDone] = useState('');

  const submit = async () => {
    setLoading(true);
    setError('');
    setDone('');
    try {
      const correction_score = parseFloat(score);
      if (!Number.isFinite(correction_score) || correction_score < 0 || correction_score > 1) {
        throw new Error('Correction score must be a number between 0 and 1.');
      }
      if (!requestId.trim()) {
        throw new Error('A request_id is required so feedback can be correlated with the prediction.');
      }
      await api.submitFeedback(tenant, {
        request_id: requestId.trim(),
        corrected,
        correction_score,
        observed_risk_level: observedRisk,
      });
      setDone('Feedback accepted. The gateway counts corrected prompts by risk level into its telemetry; the Phase 4 persistent store keeps the full audit-grade records.');
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="space-y-4">
      <h2 className="text-xl font-bold text-slate-900 dark:text-slate-100">Calibration &amp; Feedback</h2>

      <Card title="Submit outcome feedback">
        {error && <ErrorBox error={error} />}
        {done && (
          <div role="status" className="mb-3 rounded-lg border border-emerald-300 bg-emerald-50 p-3 text-sm text-emerald-800 dark:border-emerald-800 dark:bg-emerald-950 dark:text-emerald-200">
            {done}
          </div>
        )}
        <div className="grid gap-3 md:grid-cols-2">
          <label className="text-sm font-medium text-slate-700 dark:text-slate-300">
            Tenant
            <input
              value={tenant}
              onChange={(e) => setTenant(e.target.value)}
              className="mt-1 block w-full rounded border border-slate-300 p-2 font-mono text-sm dark:border-slate-600 dark:bg-slate-900"
            />
          </label>
          <label className="text-sm font-medium text-slate-700 dark:text-slate-300">
            Request ID (correlates with the prediction)
            <input
              value={requestId}
              onChange={(e) => setRequestId(e.target.value)}
              className="mt-1 block w-full rounded border border-slate-300 p-2 font-mono text-sm dark:border-slate-600 dark:bg-slate-900"
              placeholder="req-…"
            />
          </label>
          <label className="text-sm font-medium text-slate-700 dark:text-slate-300">
            Was a correction needed?
            <select
              value={corrected ? 'yes' : 'no'}
              onChange={(e) => setCorrected(e.target.value === 'yes')}
              className="mt-1 block w-full rounded border border-slate-300 p-2 dark:border-slate-600 dark:bg-slate-900"
            >
              <option value="yes">Yes — output needed correcting</option>
              <option value="no">No — output was fine</option>
            </select>
          </label>
          <label className="text-sm font-medium text-slate-700 dark:text-slate-300">
            Correction score (0 = useless, 1 = perfect after correction)
            <input
              value={score}
              onChange={(e) => setScore(e.target.value)}
              className="mt-1 block w-full rounded border border-slate-300 p-2 font-mono text-sm dark:border-slate-600 dark:bg-slate-900"
            />
          </label>
          <label className="text-sm font-medium text-slate-700 dark:text-slate-300">
            Observed risk level
            <select
              value={observedRisk}
              onChange={(e) => setObservedRisk(e.target.value as typeof observedRisk)}
              className="mt-1 block w-full rounded border border-slate-300 p-2 dark:border-slate-600 dark:bg-slate-900"
            >
              <option value="green">green</option>
              <option value="yellow">yellow</option>
              <option value="red">red</option>
            </select>
          </label>
        </div>
        <button onClick={submit} disabled={loading} className="mt-3 rounded bg-sky-600 px-4 py-2 text-white disabled:opacity-50">
          Submit feedback
        </button>
        {loading && <Loading label="Submitting…" />}
      </Card>

      <Card title="Adaptive calibration (server-side)">
        <ul className="list-disc space-y-1 pl-5 text-sm text-slate-600 dark:text-slate-400">
          <li>Threshold proposals come from recorded feedback statistics — never from vibes. ≥20 records required before any tuning.</li>
          <li>Changes are bounded (≤0.05 per adjustment, hard bounds [0.25, 0.85] on the red threshold).</li>
          <li>High-impact changes require human approval (<code>approved_by</code>) — unapproved changes are rejected.</li>
          <li>Every change is written to the calibration log with a rationale <em>before</em> applying, and can be reverted.</li>
          <li>Metrics (precision, recall, false-positive rate, intervention success) are computed from recorded predictions and outcomes — never invented.</li>
        </ul>
      </Card>
    </div>
  );
}
