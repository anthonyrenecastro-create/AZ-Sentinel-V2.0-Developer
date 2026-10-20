import { describe, expect, it, beforeEach, vi } from 'vitest';
import { api, getApiKey, setApiKey, clearApiKey } from './client';

describe('api client', () => {
  beforeEach(() => {
    clearApiKey();
    vi.restoreAllMocks();
  });

  it('health() calls /v1/health and returns the payload', async () => {
    const payload = { status: 'ok', engine_seed: 7 };
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve(payload),
    }));
    const result = await api.health();
    expect(result).toEqual(payload);
    expect(globalThis.fetch).toHaveBeenCalledWith('/v1/health', expect.objectContaining({}));
  });

  it('stabilize() POSTs the metric window and tenant', async () => {
    let seenUrl = '';
    let seenBody = '';
    vi.stubGlobal('fetch', vi.fn().mockImplementation((url: string, init: RequestInit) => {
      seenUrl = url;
      seenBody = init.body as string;
      return Promise.resolve({
        ok: true,
        json: () => Promise.resolve({ drift_score: 0.1 }),
      });
    }));
    await api.stabilize([0.1, 0.2, 0.3], 'acme');
    expect(seenUrl).toBe('/v1/stabilize');
    const body = JSON.parse(seenBody);
    expect(body.tenant_id).toBe('acme');
    expect(body.metric_window).toEqual([0.1, 0.2, 0.3]);
    expect(body.request_id).toMatch(/^req-/);
  });

  it('telemetry() unwraps the status envelope', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({ status: 'ok', metrics: { requests_total: 42 } }),
    }));
    const result = await api.telemetry();
    expect(result.requests_total).toBe(42);
  });

  it('throws an Error carrying the status on HTTP errors', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: false,
      status: 401,
      statusText: 'Unauthorized',
      text: () => Promise.resolve(''),
    }));
    await expect(api.health()).rejects.toThrow('401');
  });

  it('sends X-API-Key when a key is stored, and round-trips the key', async () => {
    setApiKey('azs_test_key');
    expect(getApiKey()).toBe('azs_test_key');
    let seenHeaders: Record<string, string> = {};
    vi.stubGlobal('fetch', vi.fn().mockImplementation((_url: string, init: RequestInit) => {
      seenHeaders = (init.headers as Record<string, string>) ?? {};
      return Promise.resolve({ ok: true, json: () => Promise.resolve({}) });
    }));
    await api.health();
    expect(seenHeaders['X-API-Key']).toBe('azs_test_key');
  });

  it('omits X-API-Key when no key is stored', async () => {
    let seenHeaders: Record<string, string> = { sentinel: 'x' };
    vi.stubGlobal('fetch', vi.fn().mockImplementation((_url: string, init: RequestInit) => {
      seenHeaders = (init.headers as Record<string, string>) ?? {};
      return Promise.resolve({ ok: true, json: () => Promise.resolve({}) });
    }));
    await api.health();
    expect(seenHeaders['X-API-Key']).toBeUndefined();
  });
});
