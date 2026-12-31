import { afterEach, expect, it, vi } from 'vitest';

import { subscribePush } from './push';

afterEach(() => {
	vi.unstubAllGlobals();
});

function stubBrowser() {
	vi.stubGlobal('window', { PushManager: function PushManager() {} });
	vi.stubGlobal('navigator', {
		serviceWorker: {
			getRegistration: async () => ({
				pushManager: {
					subscribe: async () => ({ toJSON: () => ({ endpoint: 'https://ntfy.sh/up/abc', keys: {} }) })
				}
			}),
			ready: Promise.resolve(),
			register: async () => ({})
		}
	});
}

it('passes the server refusal message back to the person', async () => {
	stubBrowser();
	vi.stubGlobal(
		'fetch',
		vi
			.fn()
			.mockResolvedValueOnce({ ok: true, json: async () => ({ publicKey: 'AQID' }) })
			.mockResolvedValueOnce({
				ok: false,
				status: 400,
				json: async () => ({ error: 'Push endpoint host ntfy.sh is not a public address' })
			})
	);
	const result = await subscribePush();
	expect(result.subscription).toBeNull();
	expect(result.error).toBe('Push endpoint host ntfy.sh is not a public address');
});

it('returns the subscription when the server accepts it', async () => {
	stubBrowser();
	const sub = { endpoint: 'https://ntfy.sh/up/abc' };
	vi.stubGlobal(
		'fetch',
		vi
			.fn()
			.mockResolvedValueOnce({ ok: true, json: async () => ({ publicKey: 'AQID' }) })
			.mockResolvedValueOnce({ ok: true, json: async () => ({ ok: true }) })
	);
	// Use the same object shape pushManager.subscribe returns in the refusal test.
	vi.stubGlobal('navigator', {
		serviceWorker: {
			getRegistration: async () => ({ pushManager: { subscribe: async () => sub } }),
			ready: Promise.resolve(),
			register: async () => ({})
		}
	});
	Object.assign(sub, { toJSON: () => ({ endpoint: sub.endpoint, keys: {} }) });
	const result = await subscribePush();
	expect(result.subscription).toBe(sub);
	expect(result.error).toBe('');
});
