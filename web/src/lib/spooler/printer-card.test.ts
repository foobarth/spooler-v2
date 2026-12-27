import { describe, expect, it } from 'vitest';
import { render } from 'svelte/server';
import PrinterCard from './PrinterCard.svelte';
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
	it('puts the print on the picture and the controls right under it', () => {
		const s = text();
		before(s, 'hook.gcode', 'Layer 51 / 120');
		before(s, 'Layer 51 / 120', 'Pause');
		before(s, 'Stop', '41m elapsed');
	});

	it('puts every message under the controls, so they keep their place', () => {
		const paused = text({ state: 'paused', state_reason: { kind: 'pause', initiated_by: 'printer', message: 'Filament ran out', code: 1 } });
		before(paused, 'Resume', 'Filament ran out');
		const failed = text({ state: 'error', state_reason: { kind: 'error', initiated_by: 'printer', message: 'Nozzle clog', code: 103 } });
		before(failed, 'Print a file', 'Nozzle clog');
		before(text({ standalone_fault: { message: 'Fan stuck', code: 5 } }), 'Stop', 'Fan stuck');
	});

	it('lists the next two events of the file under the controls', () => {
		const s = text({
			gcode_events: [
				{ kind: 'pause', layer: 79, pct: 67 },
				{ kind: 'filament_change', layer: 99, pct: 83, tool: 1, color: '#e06a2b', material: 'PETG' },
				{ kind: 'pause', layer: 109, pct: 91 }
			]
		});
		before(s, 'Stop', 'Pause at layer 80');
		expect(s).toContain('Filament change to PETG at layer 100');
		expect(s).not.toContain('layer 110');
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
});
