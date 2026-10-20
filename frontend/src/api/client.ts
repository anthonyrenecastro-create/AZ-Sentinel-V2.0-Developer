/**
 * AZ Sentinel API client.
 * All data comes from the real gateway endpoints — no fabricated measurements.
 */

export interface StabilizeResponse {
  request_id: string;
  drift_score: number;
  risk_level: 'green' | 'yellow' | 'red';
  actions: string[];
  diagnostics: Record<string, number>;
  stabilized_vector: number[];
}

export interface TelemetrySnapshot {
  requests_total: number;
  stabilize_success_total: number;
  stabilize_error_total: number;
  drift_incidents_prevented: number;
  feedback_total: number;
  false_positive_total: number;
  p95_latency_ms: number;
}

interface TelemetryEnvelope {
  status: string;
  metrics: TelemetrySnapshot;
}

export interface HealthResponse {
  status: string;
  version?: string;
  [key: string]: unknown;
}

export interface FeedbackPayload {
  request_id: string;
  corrected: boolean;
  correction_score: number; // 0..1
  observed_risk_level?: 'green' | 'yellow' | 'red';
}

const API_KEY_STORAGE = 'az-sentinel-api-key';

export function getApiKey(): string | null {
  return localStorage.getItem(API_KEY_STORAGE);
}

export function setApiKey(key: string): void {
  localStorage.setItem(API_KEY_STORAGE, key);
}

export function clearApiKey(): void {
  localStorage.removeItem(API_KEY_STORAGE);
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const apiKey = getApiKey();
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...((init.headers as Record<string, string>) || {}),
  };
  if (apiKey) {
    headers['X-API-Key'] = apiKey;
  }
  const resp = await fetch(path, { ...init, headers });
  if (!resp.ok) {
    const body = await resp.text().catch(() => '');
    throw new Error(`API ${resp.status} on ${path}: ${body.slice(0, 200) || resp.statusText}`);
  }
  return resp.json() as Promise<T>;
}

export const api = {
  health: () => request<HealthResponse>('/v1/health'),

  telemetry: async (): Promise<TelemetrySnapshot> => {
    const env = await request<TelemetryEnvelope>('/v1/telemetry');
    return env.metrics;
  },

  stabilize: (metric_window: number[], tenant_id = 'default', text?: string, embedding?: number[]) =>
    request<StabilizeResponse>('/v1/stabilize', {
      method: 'POST',
      body: JSON.stringify({
        tenant_id,
        request_id: `req-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
        metric_window,
        text: text ?? `metric window of ${metric_window.length} values`,
        embedding,
      }),
    }),

  submitFeedback: (tenant_id: string, payload: FeedbackPayload) =>
    request<{ status: string; request_id: string }>('/v1/feedback', {
      method: 'POST',
      body: JSON.stringify({ tenant_id, ...payload }),
    }),

  resetBaseline: (tenant_id = 'default') =>
    request<{ tenant_id: string; reset: boolean }>('/v1/baseline/reset', {
      method: 'POST',
      body: JSON.stringify({ tenant_id }),
    }),

  telemetryPrometheus: async (): Promise<string> => {
    const apiKey = getApiKey();
    const resp = await fetch('/v1/telemetry', {
      headers: {
        Accept: 'text/plain',
        ...(apiKey ? { 'X-API-Key': apiKey } : {}),
      },
    });
    if (!resp.ok) throw new Error(`API ${resp.status} on /v1/telemetry`);
    return resp.text();
  },
};
