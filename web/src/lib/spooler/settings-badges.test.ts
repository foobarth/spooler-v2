import { afterEach, describe, expect, it } from 'vitest';
import { render } from 'svelte/server';
import ApiPage from '../../routes/settings/api/+page.svelte';
import PrintersPage from '../../routes/settings/printers/+page.svelte';
import { live } from './live.svelte';
import { parsePrinterTypes } from './printer-types';
import type { Feature, Printer } from './models';

const feature = (over: Partial<Feature> = {}): Feature => ({
	key: 'external_api', name: 'External API', description: '', enabled: false,
	locked: false, lock_reason: '', missing: false, risky: true, requires: [], ...over
});

const printer = (over: Partial<Printer> = {}): Printer => ({
	id: 'p1', name: 'Elli', printer_type: 'cc2', ip: '192.0.2.10', connected: true,
	capabilities: [], ...over
}) as Printer;

afterEach(() => {
	live.features = {};
	live.printers = {};
	live.printerTypes = [];
	live.buttons = [];
	live.perms = [];
	live.user = null;
});

describe('settings risk and experimental badges', () => {
	it('shows the API risk badge from the external API feature flag', () => {
		live.perms = ['settings.manage', 'apitokens.manage'];
		live.features = { external_api: feature() };
		expect(render(ApiPage).body).toContain('Risky');
		live.features = { external_api: feature({ risky: false }) };
		expect(render(ApiPage).body).not.toContain('Risky');
	});

	it('marks experimental printer rows and leaves ordinary ones unmarked', () => {
		live.perms = ['settings.manage'];
		live.printerTypes = parsePrinterTypes([
			{ type: 'cc2', name: 'CC2 – Centauri Carbon 2 (MQTT)', capabilities: [], access_code_required: true, experimental: false },
			{ type: 'moonraker', name: 'Klipper – Moonraker HTTP API', capabilities: [], access_code_required: false, experimental: true }
		]);
		live.printers = {
			p1: printer(),
			p2: printer({ id: 'p2', name: 'Voron', printer_type: 'moonraker', ip: '192.0.2.12' })
		};
		const body = render(PrintersPage).body;
		expect(body.match(/>Experimental</g) ?? []).toHaveLength(1);
		const voron = body.slice(body.indexOf('Voron'));
		expect(voron).toContain('Experimental');
	});
});
