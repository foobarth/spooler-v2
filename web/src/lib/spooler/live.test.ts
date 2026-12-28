import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { live, wsUrl } from './live.svelte';

// Spoolman is optional. With it off the server answers its routes with 403, so
// the page must not ask, and must not ask before it knows whether it's on.
describe('Spoolman calls follow the feature switch', () => {
	const fetch = vi.fn(async () => new Response('[]', { status: 200 }));
	beforeEach(() => {
		fetch.mockClear();
		vi.stubGlobal('fetch', fetch);
	});
	afterEach(() => vi.unstubAllGlobals());
	const asked = () => fetch.mock.calls.map((c) => String((c as unknown[])[0]));

	it('does not ask Spoolman while the features are not known yet', async () => {
		live.applyFeatures([]);
		await live.loadSpools();
		await live.loadLedger();
		expect(asked()).toEqual([]);
	});

	it('does not ask Spoolman when it is turned off', async () => {
		live.applyFeatures([{ key: 'spoolman', enabled: false } as never]);
		await live.loadSpools();
		await live.loadLedger();
		expect(asked()).toEqual([]);
	});

	it('asks when it is on', async () => {
		live.applyFeatures([{ key: 'spoolman', enabled: true } as never]);
		await live.loadSpools();
		await live.loadLedger();
		expect(asked()).toEqual(['/api/spoolman/api/v1/spool', '/api/spoolman-ledger']);
	});
});

describe('the live WebSocket URL', () => {
	afterEach(() => {
		vi.unstubAllEnvs();
		vi.unstubAllGlobals();
	});

	it('uses the dev server default or VITE_SPOOLER_WS in development', () => {
		vi.stubEnv('DEV', true);
		vi.stubEnv('VITE_SPOOLER_WS', undefined);
		expect(wsUrl()).toBe('ws://localhost:8080/ws');
		vi.stubEnv('VITE_SPOOLER_WS', 'ws://spooler.test/ws');
		expect(wsUrl()).toBe('ws://spooler.test/ws');
	});

	it('uses same-origin /ws on HTTP and HTTPS in production, never the old 8766 port', () => {
		vi.stubEnv('DEV', false);
		vi.stubGlobal('location', { protocol: 'http:', host: 'spooler.test:8080' });
		expect(wsUrl()).toBe('ws://spooler.test:8080/ws');
		vi.stubGlobal('location', { protocol: 'https:', host: 'spooler.test:8443' });
		expect(wsUrl()).toBe('wss://spooler.test:8443/ws');
	});
});

describe('generic network discovery', () => {
	it('stores the discovered list and stops the scan', () => {
		live.scanning = true;
		live.discovered = [];
		live.handle({
			type: 'discovery_result',
			printers: [
				{ type: 'cc1', ip: '192.0.2.5', name: 'Workshop' },
				{ type: 'cc2', ip: '192.0.2.6', name: 'Bench', id: 'MB6' },
				{ type: 'cc1', ip: '192.0.2.5', name: 'Duplicate' }
			]
		});
		expect(live.scanning).toBe(false);
		expect(live.discovered).toEqual([
			{ type: 'cc1', ip: '192.0.2.5', name: 'Workshop', id: null },
			{ type: 'cc2', ip: '192.0.2.6', name: 'Bench', id: 'MB6' }
		]);
	});

	it('ignores the old Elegoo-only discovery message', () => {
		live.addPrinter = null;
		live.discovered = [];
		live.handle({ type: 'cc2_discovered', ips: ['192.0.2.7'] });
		expect(live.addPrinter).toBeNull();
		expect(live.discovered).toEqual([]);
	});
});

describe('the queue reloads when the server announces a change', () => {
	afterEach(() => vi.unstubAllGlobals());

	it('refetches the queue on queue_changed while the feature is on', async () => {
		const fetch = vi.fn(async () => new Response(JSON.stringify({ jobs: [{ id: 'j1', status: 'assigned' }] }), { status: 200 }));
		vi.stubGlobal('fetch', fetch);
		live.applyFeatures([{ key: 'job_queue', enabled: true } as never]);
		live.queue = [];
		live.handle({ type: 'queue_changed' });
		await vi.waitFor(() => expect(live.queue).toEqual([{ id: 'j1', status: 'assigned' }]));
		expect(fetch.mock.calls.map((c) => String((c as unknown[])[0]))).toContain('/api/queue');
	});
});
