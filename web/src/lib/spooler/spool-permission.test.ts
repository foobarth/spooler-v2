import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { render } from 'svelte/server';
import LedgerCard from './LedgerCard.svelte';
import PrinterCard from './PrinterCard.svelte';
import SpoolsPage from '../../routes/spools/+page.svelte';
import { live } from './live.svelte';
import { spoolGroups } from './spools';
import { spoolsUi } from './spools-ui.svelte';
import type { Printer, Spool } from './models';

const spool = {
	id: 7, remaining_weight: 800, initial_weight: 1000, location: 'Bench',
	filament: { name: 'Basic', material: 'PLA', color_hex: '00aa00', vendor: { name: 'Example' } }
} as unknown as Spool;

const printer = (over: Partial<Printer> = {}): Printer => ({
	id: 'p1', name: 'Bench', printer_type: 'cc2', connected: true, state: 'idle',
	firmware_version: null, attrs: {}, camera_url: null, camera_connected: null,
	filename: '', progress: 0, layer: 0, total_layer: 0, time_remaining: 0,
	time_elapsed: 0, server_time: 0, filament_g: 0, filament_planned_g: null,
	gcode_pauses: [], nozzle_temp: 0, nozzle_target: 0, bed_temp: 0, bed_target: 0,
	chamber_temp: 0, chamber_target: 0, tray_slots: 0, canvas: null, tray_spools: [],
	status: {}, ...over
});
const canvas: Partial<Printer> = {
	tray_slots: 1,
	canvas: { active_tray: -1, trays: [{ id: 0, status: 1, material: 'PLA', name: 'Basic', brand: null, color: '#00AA00' }] }
};

const signIn = (...perms: string[]) => {
	live.user = 'emma';
	live.perms = perms;
};

/** The rendered buttons as { text, disabled }, whatever their classes are. */
const buttons = (body: string) =>
	[...body.replace(/<!--.*?-->/g, '').matchAll(/<button((?:"[^"]*"|[^>"])*)>(.*?)<\/button>/gs)].map(([, attrs, inner]) => ({
		text: inner.replace(/<(?:"[^"]*"|[^>"])*>/g, ' ').replace(/\s+/g, ' ').trim(),
		disabled: /\sdisabled(=|\s|$)/.test(attrs)
	}));
const named = (body: string, text: string) => buttons(body).filter((b) => b.text.includes(text));

beforeEach(() => {
	live.features = { spoolman: { enabled: true } } as unknown as typeof live.features;
	live.spools = [spool];
});

afterEach(() => {
	live.features = {};
	live.spools = [];
	live.ledger = [];
	live.perms = [];
	live.user = null;
	spoolsUi.open.clear();
});

describe('a user without the Manage filament permission', () => {
	it('sees the spools but cannot add or remove one', () => {
		for (const g of spoolGroups([spool])) spoolsUi.open.add(g.key);
		signIn('view');
		const reading = render(SpoolsPage).body;
		expect(reading).toContain('800 g');
		expect(named(reading, 'Add spool')).toEqual([]);
		expect(named(reading, 'Remove')).toEqual([]);

		signIn('view', 'filament.manage');
		const managing = render(SpoolsPage).body;
		expect(named(managing, 'Add spool')).toHaveLength(1);
		expect(named(managing, 'Remove')).toHaveLength(1);
	});

	it('is not offered to add the first spool either', () => {
		live.spools = [];
		signIn('view');
		const reading = render(SpoolsPage).body;
		expect(reading).toContain('No spools yet');
		expect(named(reading, 'Add spool')).toEqual([]);

		signIn('view', 'filament.manage');
		expect(named(render(SpoolsPage).body, 'Add spool')).toHaveLength(2);
	});

	it('sees a waiting deduction but cannot retry or discard it', () => {
		live.ledger = [{ id: 'a', status: 'failed', grams: 12, spool_id: 7, printer_name: 'Bench' }];
		signIn('view');
		const reading = render(LedgerCard).body;
		expect(reading).toContain('not yet in Spoolman');
		expect(buttons(reading)).toEqual([]);

		signIn('view', 'filament.manage');
		expect(buttons(render(LedgerCard).body).map((b) => b.text)).toEqual(['Try again now', 'Discard']);
	});

	it.each([
		['a Canvas slot', canvas, [], 'PLA'],
		['the assigned spool', {}, [spool], '800 g'],
		['an empty printer', {}, [], 'No spool assigned']
	] as [string, Partial<Printer>, Spool[], string][])('cannot pick a spool for %s', (_, over, spools, text) => {
		const card = () => render(PrinterCard, { props: { p: printer(over), spools } }).body;
		signIn('view');
		const reading = card();
		expect(named(reading, text).map((b) => b.disabled)).toEqual([true]);
		expect(reading).not.toMatch(/Link a spool|Change the spool|· Assign/);

		signIn('view', 'filament.manage');
		expect(named(card(), text).map((b) => b.disabled)).toEqual([false]);
	});
});
