import { afterEach, describe, expect, it } from 'vitest';
import { render } from 'svelte/server';
import Controls from './Controls.svelte';
import { live } from './live.svelte';
import { pluginUi } from './plugin-ui.svelte';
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

afterEach(() => {
	live.buttons = [];
	pluginUi.apply(null);
});

describe('the printer card action strip', () => {
	it('puts plugin actions and webhook buttons in one strip with one overflow menu', () => {
		live.buttons = [
			{ id: 'w1', label: 'Dry 4 h', kind: 'webhook', placement: 'p1' },
			{ id: 'w2', label: 'Cool down', kind: 'webhook', placement: 'p1' }
		];
		pluginUi.apply({
			contract: 1,
			slots: [{
				slot: 'printer.card.actions', plugin_id: 'dryer', key: 'p1', permission: 'view',
				components: [{ component: 'button', data: { label: 'Power off', action: 'power_off' } }]
			}]
		});
		const body = render(Controls, { props: { p: printer() } }).body;
		expect(body).toContain('card-actions-wide');
		expect(body).toContain('card-actions-compact');
		expect(body).toContain('Power off');
		expect(body).toContain('Dry 4 h');
		expect(body).toContain('Cool down');
		expect(body).toContain('aria-label="More actions"');
		expect(body.match(/card-actions-wide/g)).toHaveLength(1);
		expect(body.match(/border-t px-4 py-2/g)).toHaveLength(1);
	});
});
