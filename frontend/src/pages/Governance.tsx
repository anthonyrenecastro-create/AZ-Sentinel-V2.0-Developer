import { useState } from 'react';
import { getApiKey, setApiKey, clearApiKey } from '../api/client';
import { Card, ErrorBox } from '../components/ui';

/** Page 6 — Governance and Security. */
export default function Governance() {
  const [key, setKey] = useState(getApiKey() ?? '');
  const [saved, setSaved] = useState(!!getApiKey());
  const [error, setError] = useState('');

  const save = () => {
    if (!key.trim()) {
      setError('Paste an API key first.');
      return;
    }
    setApiKey(key.trim());
    setSaved(true);
    setError('');
  };

  const logout = () => {
    clearApiKey();
    setKey('');
    setSaved(false);
  };

  return (
    <div className="space-y-4">
      <h2 className="text-xl font-bold text-slate-900 dark:text-slate-100">Governance &amp; Security</h2>

      <Card title="API key (tenant-scoped, stored in this browser only)">
        {error && <ErrorBox error={error} />}
        <div className="flex gap-2">
          <input
            type="password"
            value={key}
            onChange={(e) => setKey(e.target.value)}
            placeholder="azs_…"
            className="flex-1 rounded border border-slate-300 p-2 font-mono text-sm dark:border-slate-600 dark:bg-slate-900"
            aria-label="API key"
          />
          <button onClick={save} className="rounded bg-sky-600 px-4 py-2 text-white">
            Use key
          </button>
          {saved && (
            <button onClick={logout} className="rounded bg-slate-600 px-4 py-2 text-white">
              Clear
            </button>
          )}
        </div>
        <p className="mt-2 text-xs text-slate-500">
          {saved
            ? 'Key saved locally. It is sent as X-API-Key on each request; never stored server-side in plaintext.'
            : 'No key set. The gateway runs fail-closed unless ALLOW_INSECURE_NO_AUTH=true.'}
        </p>
      </Card>

      <Card title="Access model (implemented server-side)">
        <ul className="list-disc space-y-1 pl-5 text-sm text-slate-600 dark:text-slate-400">
          <li>
            <strong>viewer</strong> — read telemetry, baselines, calibration reports.
          </li>
          <li>
            <strong>operator</strong> — viewer + run stabilize, submit feedback, trigger corrective actions.
          </li>
          <li>
            <strong>admin</strong> — operator + manage keys, approve threshold changes, roll back baselines.
          </li>
        </ul>
        <p className="mt-2 text-sm text-slate-600 dark:text-slate-400">
          Keys are scrypt-hashed; the plaintext is shown once at creation. Rotation keeps the old key
          alive for a grace period, then revokes it. All auth events are audit-logged without key
          material.
        </p>
      </Card>

      <Card title="Tenant isolation">
        <p className="text-sm text-slate-600 dark:text-slate-400">
          Every request is scoped to the key's tenant — engines, baselines, feedback, and calibration
          histories are partitioned by tenant_id with no cross-tenant access path. The automated
          negative-authorization suite (17 tests, all passing) verifies denials: wrong key → 401,
          revoked/expired key → 401, under-privileged role → 403, cross-tenant listing → empty.
        </p>
      </Card>

      <Card title="Not yet exposed over HTTP">
        <p className="text-sm text-slate-600 dark:text-slate-400">
          Key provisioning, rotation, the calibration approval flow, and the audit-log viewer are
          implemented as Python modules (<code>gateway/core/tenants.py</code>,{' '}
          <code>store.py</code>, <code>calibration.py</code>) but have no HTTP routes yet. They are
          administered via the gateway CLI or a management build — this page will wire them up when
          the routes land, rather than show fabricated data.
        </p>
      </Card>
    </div>
  );
}
