import { afterEach, describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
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
	live.autoOffSkipped = {};
	live.quietHours = null;
	live.nozzleCooledThreshold = 50;
});

describe('the printer card power button', () => {
	it('stays focusable with aria-disabled and explains itself while printing without auto-off', () => {
		live.buttons = [{ ...button, auto_off: false }];
		live.buttonStates = { b1: 'on' };
		const { body } = render(Controls, { props: { p: printer({ state: 'printing' }) } });
		expect(body).toContain('aria-disabled="true"');
		expect(body).toContain('Power: on · stop the print before switching the power off');
		expect(body).toContain('cursor-not-allowed opacity-50');
		expect(body).not.toContain('disabled=""');
	});

	it('opens auto-off options instead of disabling while printing with usable auto-off', () => {
		live.buttons = [{ ...button, vendor: 'home_assistant' as const }];
		live.buttonStates = { b1: 'on' };
		const { body } = render(Controls, { props: { p: printer({ state: 'printing' }) } });
		expect(body).toContain('Power: on · switches off 5 min after the nozzle cools · press for auto-off options');
		expect(body).toContain('aria-haspopup="menu"');
		expect(body).not.toContain('aria-disabled="true"');
		const source = readFileSync(resolve(import.meta.dirname, 'Controls.svelte'), 'utf8');
		expect(source).toContain('Skip auto-off after this print');
		expect(source).toContain('Cancel automatic switch-off');
		expect(source).toContain('Turn off auto-off in general');
	});

	it('says that auto-off is skipped for this print, and no longer promises to switch off', () => {
		live.buttons = [{ ...button, vendor: 'home_assistant' as const }];
		live.buttonStates = { b1: 'on' };
		live.autoOffSkipped = { b1: true };
		const { body } = render(Controls, { props: { p: printer({ state: 'printing' }) } });
		expect(body).toContain('Power: on · auto-off is skipped for this print · press for auto-off options');
		expect(body).not.toContain('switches off 5 min after');
	});

	it('does not promise auto-off during a print when quiet hours are closed', () => {
		live.buttons = [{ ...button, vendor: 'home_assistant' as const, auto_off_mode: 'quiet_hours' as const }];
		live.buttonStates = { b1: 'on' };
		live.quietHours = { enabled: true, open: false, queue: false, start: '22:00', end: '07:00', timezone: '' };
		const { body } = render(Controls, { props: { p: printer({ state: 'printing' }) } });
		expect(body).toContain('aria-disabled="true"');
		expect(body).toContain('auto-off runs only if this print ends inside quiet hours');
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
