import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { live } from './live.svelte';

// Spools, print requests and the ledger wait for the switches, so one failed
// answer at the start must not keep them away until the page is reloaded.
beforeEach(() => {
	vi.useFakeTimers();
	live.applyFeatures([]);
});
afterEach(() => {
	vi.useRealTimers();
	vi.unstubAllGlobals();
});

const on = () => new Response('[{"key": "print_requests", "enabled": true}]', { status: 200 });
const asked = (fetch: ReturnType<typeof vi.fn>) => fetch.mock.calls.filter(([u]) => u === '/api/features').length;

it('asks for the feature switches again when the first answer fails', async () => {
	const fetch = vi.fn(async (url: string): Promise<Response> => (url !== '/api/features' ? new Response('{}') : asked(fetch) === 1 ? new Response('', { status: 503 }) : on()));
	vi.stubGlobal('fetch', fetch);
	await live.loadFeatures();
	expect(live.features.print_requests).toBeUndefined();
	await vi.advanceTimersByTimeAsync(5000);
	expect(live.features.print_requests?.enabled).toBe(true);
	await vi.advanceTimersByTimeAsync(60_000);
	expect(asked(fetch)).toBe(2);
});

it('does not keep asking when nobody is signed in', async () => {
	const fetch = vi.fn(async (_url: string) => new Response('', { status: 401 }));
	vi.stubGlobal('fetch', fetch);
	await live.loadFeatures();
	await vi.advanceTimersByTimeAsync(60_000);
	expect(asked(fetch)).toBe(1);
});

it('asks again after an answer that is not JSON, as from a proxy, and only once at a time', async () => {
	const fetch = vi.fn(async (url: string): Promise<Response> => (url !== '/api/features' ? new Response('{}') : asked(fetch) <= 3 ? new Response('<html>', { status: 200 }) : on()));
	vi.stubGlobal('fetch', fetch);
	await Promise.all([live.loadFeatures(), live.loadFeatures(), live.loadFeatures()]);
	await vi.advanceTimersByTimeAsync(5000);
	expect(live.features.print_requests?.enabled).toBe(true);
	await vi.advanceTimersByTimeAsync(60_000);
	expect(asked(fetch)).toBe(4);
});
