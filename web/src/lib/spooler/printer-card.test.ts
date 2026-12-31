import { describe, expect, it } from 'vitest';
import { render } from 'svelte/server';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import PrinterCard from './PrinterCard.svelte';
import { history } from './history.svelte';
import { live } from './live.svelte';
import { pluginUi } from './plugin-ui.svelte';
import type { Printer } from './models';

const printer = (over: Partial<Printer> = {}): Printer => ({
	id: 'p1', name: 'CC2', printer_type: 'cc2', connected: true, state: 'printing',
	firmware_version: null, attrs: {}, camera_url: null, camera_connected: null,
	filename: 'hook.gcode', progress: 42, layer: 51, total_layer: 120, time_remaining: 3360,
	time_elapsed: 2460, server_time: 0, filament_g: 12.4, filament_planned_g: 31,
	gcode_pauses: [], nozzle_temp: 220, nozzle_target: 220, bed_temp: 60, bed_target: 60,
	chamber_temp: 31, chamber_target: 0, tray_slots: 0, canvas: null, tray_spools: [],
	status: {}, ...over
});
// What a person reads, in order.
const text = (over: Partial<Printer> = {}) =>
	render(PrinterCard, { props: { p: printer(over), spools: [] } }).body.replace(/<!--.*?-->/g, '').replace(/<(?:"[^"]*"|[^>"])*>/g, ' ').replace(/\s+/g, ' ');
const before = (s: string, a: string, b: string) => {
	expect(s).toContain(a);
	expect(s).toContain(b);
	expect(s.indexOf(a), `${a} before ${b}`).toBeLessThan(s.indexOf(b));
};

describe('the printer card', () => {
	it('puts the filename at the top of the picture, percentage at the bottom, layers under the controls', () => {
		const s = text();
		before(s, 'hook.gcode', 'CC2');
		before(s, 'CC2', '42%');
		before(s, '42%', 'Pause');
		before(s, 'Stop', 'Layer 51 / 120');
		expect(s).toContain('Done ');
		expect(s).toContain('12.4 / 31.0 g');
		expect(s).not.toContain('No active print');
	});

	it('puts the header pills on the picture, not in the status bar', () => {
		const s = text({ firmware_tested: false, firmware_version: '2.5.1' });
		before(s, 'fw 2.5.1 untested', 'Pause');
	});

	it('shows Obico as a standard icon status line with quiet healthy state', () => {
		const body = (state: string, extra: Record<string, number> = {}) =>
			render(PrinterCard, {
				props: { p: printer({ spaghetti: { state, at: 1_700_000_000, ...extra } }), spools: [] }
			}).body;
		const ok = body('ok');
		expect(ok).toMatch(/<li class="[^"]*text-muted-foreground[^"]*"[^>]*>.*?Obico check OK/s);
		expect(ok).not.toContain('size-2 rounded-full');
		expect(ok).not.toContain('bg-success');
		const suspect = body('suspect', { bad: 2, frames: 3 });
		expect(suspect).toMatch(/<li class="[^"]*text-warning[^"]*"[^>]*>.*?Obico check: looks off \(2 of 3 checks\)/s);
		const alert = body('alert');
		expect(alert).toMatch(/<li class="[^"]*text-danger[^"]*"[^>]*>.*?Obico check: failure detected/s);
		expect(alert).not.toContain('size-2 rounded-full');
		expect(body('unavailable')).toContain('Obico detector unreachable');
	});

	it('shows an Obico danger pill on the picture only for a detected failure during a print', () => {
		const body = (state: string, over: Partial<Printer> = {}) =>
			render(PrinterCard, {
				props: { p: printer({ spaghetti: { state, at: 1_700_000_000 }, ...over }), spools: [] }
			}).body;
		const alert = body('alert');
		const head = alert.slice(0, alert.indexOf('Pause'));
		expect(head).toContain('bg-danger text-background');
		expect(head).toContain('role="status"');
		expect(head).toContain('title="Obico thinks this print may have failed. Check the camera."');
		expect(head).toContain('Possible print failure');
		for (const other of ['ok', 'suspect', 'unavailable']) {
			expect(body(other)).not.toContain('Obico thinks this print may have failed');
		}
		expect(body('alert', { state: 'complete' })).not.toContain('Obico thinks this print may have failed');
	});

	it('links the Capturing pill to Forensics and keeps warning pills after the Obico danger pill', () => {
		const previous = live.forensicsActive;
		live.forensicsActive = [{ printer_id: 'p1', active: true }] as never;
		try {
			const body = render(PrinterCard, {
				props: { p: printer({ spaghetti: { state: 'alert', at: 1_700_000_000 } }), spools: [] }
			}).body;
			const head = body.slice(0, body.indexOf('Pause'));
			const obico = head.indexOf('Obico thinks this print may have failed');
			const capture = head.indexOf('A forensics capture is recording');
			expect(obico).toBeGreaterThan(-1);
			expect(capture).toBeGreaterThan(obico);
			expect(head).toContain('href="/settings/forensics"');
			const capturePill = head.slice(head.indexOf('href="/settings/forensics"'), head.indexOf('Capturing'));
			expect(capturePill).toContain('bg-warning text-background');
			expect(capturePill).not.toContain('bg-danger');
		} finally {
			live.forensicsActive = previous;
		}
	});

	it('puts warnings and non-OK Obico above facts and keeps quiet Obico after them', () => {
		const now = Date.now() / 1000;
		const body = (state: string) =>
			render(PrinterCard, {
				props: {
					p: printer({
						filament_notice: 'Too little filament: test spool has 10 g left, this print needs 20 g.',
						planned: { start_at: now + 3600, finish_at: now + 7200, filename: 'next.gcode' },
						spaghetti: { state, at: 1_700_000_000 },
						dataset: { pictures: 3 }
					}),
					spools: []
				}
			}).body;
		const warn = body('suspect').replace(/<!--.*?-->/g, '').replace(/<(?:"[^"]*"|[^>"])*>/g, ' ').replace(/\s+/g, ' ');
		before(warn, 'Too little filament:', 'Layer 51 / 120');
		before(warn, 'Obico check: looks off', 'Layer 51 / 120');
		before(warn, 'Obico check: looks off', 'Starts ');
		before(warn, 'Starts ', 'Layer 51 / 120');
		before(warn, 'Layer 51 / 120', 'Collecting pictures (3)');
		const ok = body('ok').replace(/<!--.*?-->/g, '').replace(/<(?:"[^"]*"|[^>"])*>/g, ' ').replace(/\s+/g, ' ');
		before(ok, 'Layer 51 / 120', 'Obico check OK');
		before(ok, 'Obico check OK', 'Collecting pictures (3)');
		const raw = body('suspect');
		const collecting = raw.slice(raw.lastIndexOf('<li', raw.indexOf('Collecting pictures (3)')), raw.indexOf('Collecting pictures (3)'));
		expect(collecting).toContain('lucide-image');
	});

	it('renders plugin status in the same compact status-line style', () => {
		try {
			pluginUi.apply({
				contract: 1,
				slots: [{
					slot: 'printer.card.status', plugin_id: 'dryer', key: 'p1', permission: 'view',
					components: [
						{ component: 'text', data: { text: 'Drying spool', tone: 'info', icon: 'wind' } },
						{ component: 'badge', data: { text: 'Warm', tone: 'warning' } }
					]
				}]
			});
			const body = render(PrinterCard, { props: { p: printer(), spools: [] } }).body;
			const start = body.indexOf('Drying spool');
		expect(start).toBeGreaterThan(-1);
			expect(body).toContain('class="space-y-1.5 border-t px-4 py-2 text-xs"');
			expect(body).toContain('gap-2 text-xs break-words text-info');
			expect(body).toContain('lucide-wind');
			expect(body).toContain('Warm');
		} finally {
			pluginUi.apply(null);
		}
	});

	it('shows unknown temperatures as a bare dash, without a degree sign', () => {
		const s = text({ connected: false, nozzle_temp: null, bed_temp: null, chamber_temp: null });
		expect(s).not.toContain('—°');
		expect(s).toContain('—');
	});

	it('shows fan speeds subtly when the printer reports fans', () => {
		const body = render(PrinterCard, {
			props: {
				p: printer({
					capabilities: ['fan_part', 'fan_aux', 'fan_chamber'],
					fan_part: 100, fan_aux: 0, fan_chamber: null
				}),
				spools: []
			}
		}).body;
		expect(body).toContain('Fans');
		expect(body).toContain('>100%<');
		expect(body).toContain('>0%<');
		expect(body).toContain('>—<');
		const idle = render(PrinterCard, { props: { p: printer(), spools: [] } }).body;
		expect(idle).not.toContain('>Fans<');
	});

	it('keeps the percentage static and offers a clickable time readout while printing', () => {
		const body = render(PrinterCard, { props: { p: printer(), spools: [] } }).body;
		expect(body).toContain('aria-label="Print time display: Showing finish time · click for elapsed"');
		expect(body).toContain('>42%<');
	});

	it('puts every message under the controls, so they keep their place', () => {
		const paused = text({ state: 'paused', state_reason: { kind: 'pause', initiated_by: 'printer', message: 'Filament ran out', code: 1 } });
		before(paused, 'Resume', 'Filament ran out');
		const failed = text({ state: 'error', state_reason: { kind: 'error', initiated_by: 'printer', message: 'Nozzle clog', code: 103 } });
		before(failed, 'Print a file', 'Nozzle clog');
		before(text({ standalone_fault: { message: 'Fan stuck', code: 5 } }), 'Stop', 'Fan stuck');
	});

	it('lists only the next event of the file, inline with the other facts', () => {
		const s = text({
			gcode_events: [
				{ kind: 'pause', layer: 79, pct: 67 },
				{ kind: 'filament_change', layer: 99, pct: 83, tool: 1, color: '#e06a2b', material: 'PETG' },
				{ kind: 'pause', layer: 109, pct: 91 }
			]
		});
		before(s, 'Stop', 'Layer 51 / 120');
		before(s, 'Layer 51 / 120', 'Pause at layer 80');
		expect(s).not.toContain('Filament change to PETG');
		expect(s).not.toContain('layer 110');
	});

	it('shows status fact labels on wide cards and keeps them for screen readers on narrow cards', () => {
		const body = render(PrinterCard, {
			props: {
				p: printer({
					eta: { remaining_s: 3360, pace: 1.08, pause_in_s: {} },
					gcode_events: [{ kind: 'pause', layer: 79, pct: 67 }]
				}),
				spools: []
			}
		}).body;
		const shown = [...body.matchAll(/<span class="[^"]*@min-\[340px\]:not-sr-only[^"]*">([^<]*)<\/span>/g)].map((m) => m[1]);
		expect(shown).toEqual(expect.arrayContaining(['Layer ', 'Filament ', 'Pace ', 'Next: ']));
		const source = readFileSync(resolve(import.meta.dirname, 'PrinterCard.svelte'), 'utf8');
		expect(source).toContain('container-type: inline-size');
	});

	it('shows the idle last-print labels on wide cards too', () => {
		const previous = history.list;
		history.list = [{ printer_id: 'p1', filename: 'vase.gcode', current_layer: 120, total_layers: 120, filament_g: 31 } as never];
		try {
			const body = render(PrinterCard, { props: { p: printer({ state: 'idle', filename: '' }), spools: [] } }).body;
			const shown = [...body.matchAll(/<span class="[^"]*@min-\[340px\]:not-sr-only[^"]*">([^<]*)<\/span>/g)].map((m) => m[1]);
			expect(shown).toEqual(expect.arrayContaining(['Last print: ', 'Layer ', 'Filament ']));
		} finally {
			history.list = previous;
		}
	});

	it('keeps what the card said before: filament used, planned start, notices', () => {
		const s = text({ filament_notice: 'Slot 2 may run out', planned: { filename: 'vase.gcode', start_at: 2_000_000_000, finish_at: null } as Printer['planned'] });
		for (const part of ['12.4 / 31.0 g', 'Slot 2 may run out', 'vase.gcode']) expect(s).toContain(part);
	});

	it('says Filament change in the status badge when the printer reports it', () => {
		const s = text({ state: 'printing', phase: 'Loading filament' });
		expect(s).toContain('Filament change');
	});

	it('offers a file instead of Pause and Stop while idle', () => {
		const s = text({ state: 'idle', filename: '' });
		expect(s).toContain('Print a file');
		expect(s).not.toMatch(/Pause|Stop/);
	});

	it('announces nothing to come once the print has ended', () => {
		const ended = text({ state: 'error', gcode_events: [{ kind: 'pause', layer: 79, pct: 67 }] });
		expect(ended).not.toContain('Pause at layer 80 ·');
	});

	it('shows the print speed as a compact percentage with the mode in its title', () => {
		const body = render(PrinterCard, { props: { p: printer({ speed_factor: 100 }), spools: [] } }).body;
		expect(body).toContain('aria-label="Print speed"');
		expect(body).toContain('title="Balanced · 100%"');
	});

	it('marks the active Canvas spool slot accessibly and distinctly', () => {
		const canvas = {
			active_tray: 0,
			trays: [
				{ id: 0, status: 2, material: 'PLA', name: null, brand: null, color: '#2F6FE4' },
				{ id: 1, status: 1, material: 'PETG', name: null, brand: null, color: '#F26A21' }
			]
		};
		const body = render(PrinterCard, {
			props: { p: printer({ tray_slots: 2, canvas: canvas as Printer['canvas'] }), spools: [] }
		}).body;
		expect(body.match(/aria-current="true"/g)).toHaveLength(1);
		expect(body).not.toContain('slot-active');
		expect(body).toContain('stroke-primary');
		expect(body).toContain('fill-primary-ink');
		expect(body).toContain('Active slot.');
	});
});
