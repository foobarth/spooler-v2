import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { live } from './live.svelte';
import { requests } from './requests.svelte';

// With print requests off the server answers 403. Until the features arrive everything
// counts as on, and the permissions can come first, so the store must wait for them.
describe('print requests follow the feature switch', () => {
	const fetch = vi.fn(async () => new Response('{"requests": [], "manage": true}', { status: 200 }));
	beforeEach(() => {
		fetch.mockClear();
		vi.stubGlobal('fetch', fetch);
		live.perms = ['requests.manage'];
	});
	afterEach(() => vi.unstubAllGlobals());

	it('does not ask while the features are not known yet', async () => {
		live.applyFeatures([]);
		await requests.load();
		expect(fetch).not.toHaveBeenCalled();
	});

	it('does not ask when print requests are off', async () => {
		live.applyFeatures([{ key: 'print_requests', enabled: false } as never]);
		await requests.load();
		expect(fetch).not.toHaveBeenCalled();
	});

	it('asks when they are on', async () => {
		live.applyFeatures([{ key: 'print_requests', enabled: true } as never]);
		await requests.load();
		expect(fetch).toHaveBeenCalledWith('/api/requests');
	});
});
