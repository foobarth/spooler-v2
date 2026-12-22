import { afterEach, describe, expect, it } from 'vitest';
import { render } from 'svelte/server';
import Controls from './Controls.svelte';
import { live } from './live.svelte';
import type { Printer } from './models';

const printer = (over: Partial<Printer> = {}): Printer => ({
	id: 'p1', name: 'CC2', printer_type: 'cc2', connected: true, state: 'idle',
	firmware_version: null, attrs: {}, camera_url: null, camera_connected: null,
	filename: '', progress: 0, layer: 0, total_layer: 0, time_remaining: 0,
	time_elapsed: 0, server_time: 0, filament_g: 0, filament_planned_g: null,
	gcode_pauses: [], nozzle_temp: 0, nozzle_target: 0, bed_temp: 0, bed_target: 0,
	chamber_temp: 0, chamber_target: 0, tray_slots: 0, canvas: null, tray_spools: [],
	status: {}, ...over
});

const button = { id: 'b1', label: 'Power', kind: 'power' as const, placement: 'p1', auto_off: true, auto_off_delay_min: 5 };

afterEach(() => {
	live.buttons = [];
	live.buttonStates = {};
	live.autoOffStates = {};
});

describe('the printer card power button', () => {
	it('stays focusable with aria-disabled and explains itself while printing', () => {
		live.buttons = [button];
		live.buttonStates = { b1: 'on' };
		const { body } = render(Controls, { props: { p: printer({ state: 'printing' }) } });
		expect(body).toContain('aria-disabled="true"');
		expect(body).toContain('Power: on · stop the print before switching the power off');
		expect(body).toContain('cursor-not-allowed opacity-50');
		expect(body).not.toContain('disabled=""');
	});

	it('shows the muted auto-off badge when enabled, highlighted while pending', () => {
		live.buttons = [button];
		live.buttonStates = { b1: 'on' };
		const idle = render(Controls, { props: { p: printer() } }).body;
		expect(idle).toContain('Power: on · switches off 5 min after the nozzle cools');
		expect(idle).toContain('bg-muted text-muted-foreground');
		expect(idle).toContain('aria-disabled="false"');

		live.autoOffStates = { b1: 'armed' };
		const pending = render(Controls, { props: { p: printer() } }).body;
		expect(pending).toContain('Power: on · will switch off once the nozzle has cooled');
		expect(pending).toContain('bg-warning text-background');
	});

	it('says when auto-off only runs during quiet hours', () => {
		live.buttons = [{ ...button, auto_off_mode: 'quiet_hours' as const }];
		live.buttonStates = { b1: 'on' };
		const idle = render(Controls, { props: { p: printer() } }).body;
		expect(idle).toContain('Power: on · switches off 5 min after the nozzle cools (quiet hours only)');
	});
});
