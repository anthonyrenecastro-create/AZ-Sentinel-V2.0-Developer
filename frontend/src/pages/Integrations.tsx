import { Card } from '../components/ui';

const ADAPTERS = [
  {
    name: 'OpenAI / compatible',
    provider: 'openai',
    status: 'Implemented (Python)',
    detail:
      'Works with OpenAI and OpenAI-compatible endpoints (vLLM, LM Studio, Together). Captures logprobs as a confidence proxy, token usage, and latency. Endpoint and model are configurable; falls back via the configured chain.',
  },
  {
    name: 'Google Gemini',
    provider: 'gemini',
    status: 'Implemented (Python)',
    detail:
      'REST adapter against generativelanguage.googleapis.com. Default model gemini-2.5-flash (gemini-2.0-flash was retired 2026-06-01). Captures usageMetadata token counts.',
  },
  {
    name: 'Ollama (local)',
    provider: 'ollama',
    status: 'Implemented (Python)',
    detail:
      'Local models via http://localhost:11434. No API key; ideal for offline/air-gapped deployments and core-engine testing without paid providers. Health check lists available models.',
  },
  {
    name: 'Generic HTTP',
    provider: 'http',
    status: 'Implemented (Python)',
    detail:
      'For custom/self-hosted model servers. Configurable prompt field, response text path, token paths, headers, and method via adapter config.',
  },
  {
    name: 'RAG application',
    provider: 'rag',
    status: 'Implemented (Python)',
    detail:
      'Wraps any base adapter with a pluggable retriever. Exposes re-rank and retrieve-more-context as executable corrective actions in the pipeline.',
  },
];

/** Page 5 — Integration Manager. */
export default function Integrations() {
  return (
    <div className="space-y-4">
      <h2 className="text-xl font-bold text-slate-900 dark:text-slate-100">Integration Manager</h2>
      <p className="text-sm text-slate-600 dark:text-slate-400">
        Model adapters live in <code>gateway/adapters/</code> and are managed server-side. Adapters
        never make stabilization decisions — they capture telemetry and expose hooks for the
        pipeline's corrective actions. Prompt/completion logging is opt-in per tenant and OFF by
        default.
      </p>
      <div className="grid gap-3 md:grid-cols-2">
        {ADAPTERS.map((a) => (
          <Card key={a.provider} title={a.name}>
            <div className="mb-2 flex items-center gap-2 text-xs">
              <span className="rounded bg-sky-100 px-2 py-0.5 font-mono text-sky-800 dark:bg-sky-900 dark:text-sky-200">
                provider: {a.provider}
              </span>
              <span className="rounded bg-emerald-100 px-2 py-0.5 text-emerald-800 dark:bg-emerald-900 dark:text-emerald-200">
                {a.status}
              </span>
            </div>
            <p className="text-sm text-slate-600 dark:text-slate-400">{a.detail}</p>
          </Card>
        ))}
      </div>
      <Card title="Pipeline (executed, not recommended)">
        <pre className="overflow-x-auto rounded bg-slate-50 p-3 font-mono text-xs dark:bg-slate-900">
          Input → Validation → Monitoring → Drift Detection → Risk Evaluation → Corrective Action →
          Re-evaluation → Response
        </pre>
        <p className="mt-2 text-sm text-slate-600 dark:text-slate-400">
          Corrective actions execute with explicit timeouts, bounded retries, per-request action
          budgets (loop prevention), cost tracking, and rollback notes. AZ Sentinel measures
          unsupported-claim rates and intervention outcomes — it does not claim to eliminate
          hallucinations.
        </p>
      </Card>
    </div>
  );
}
