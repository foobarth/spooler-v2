import { describe, expect, it } from 'vitest';
import {
	accessCodeHint,
	accessCodeLabel,
	parsePrinterTypes,
	typeEnabled,
	typeExperimental,
	typeHasCapability,
	typeLabel,
	typeNeedsAccessCode,
	typeShowsAccessCode,
	type PrinterTypeInfo
} from './printer-types';

const types: PrinterTypeInfo[] = [
	{
		type: 'cc1', name: 'CC1 – Centauri Carbon 1 (WebSocket/SDCP)', capabilities: ['temp_nozzle', 'light'],
		access_code_label: null, access_code_required: false, access_code_hint: null, builtin: true, plugin: null
	},
	{
		type: 'cc2', name: 'CC2 – Centauri Carbon 2 (MQTT)', capabilities: ['temp_nozzle', 'light'],
		access_code_label: 'MQTT password', access_code_required: true, access_code_hint: '12345', builtin: true, plugin: null
	},
	{
		type: 'moonraker', name: 'Klipper – Moonraker HTTP API', capabilities: ['temp_nozzle'],
		access_code_label: 'API key', access_code_required: false, access_code_hint: 'API key (optional)', builtin: true, plugin: null,
		experimental: true
	},
	{
		type: 'example', name: 'Example driver', capabilities: ['temp_nozzle'],
		access_code_label: 'Access code', access_code_required: true, access_code_hint: 'From the printer', builtin: false, plugin: 'example-driver',
		model_hints: ['example'], enabled: false, source: 'bundled'
	}
];

describe('printer types', () => {
	it('parses the server list and drops malformed entries', () => {
		const parsed = parsePrinterTypes([
			{ type: 'example', name: 'Example', capabilities: ['layer', 3], access_code_required: true },
			{ name: 'no type' },
			'bad'
		]);
		expect(parsed).toHaveLength(1);
		expect(parsed[0]).toMatchObject({
			type: 'example', name: 'Example', capabilities: ['layer'], access_code_required: true,
			builtin: false, plugin: null
		});
		expect(parsePrinterTypes({})).toEqual([]);
	});

	it('preserves catalog enablement, source and model hints', () => {
		const [active, disabled] = parsePrinterTypes([
			{ type: 'cc1', name: 'CC1', capabilities: [], access_code_required: false, builtin: true },
			{ type: 'example', name: 'Example', capabilities: [], access_code_required: false, enabled: false, source: 'bundled', model_hints: ['example', 3] }
		]);
		expect(active).toMatchObject({ enabled: true, source: null, model_hints: [] });
		expect(disabled).toMatchObject({ enabled: false, source: 'bundled', model_hints: ['example'] });
	});

	it('keeps the driver manufacturer and display model used by the printer header', () => {
		const [item] = parsePrinterTypes([
			{ type: 'cc2', name: 'CC2', capabilities: [], access_code_required: true, manufacturer: 'Elegoo', model: 'Centauri Carbon 2 (CC2)' },
			{ type: 'bare', name: 'Bare', capabilities: [], access_code_required: false, manufacturer: 3, model: '' }
		]);
		expect(item).toMatchObject({ manufacturer: 'Elegoo', model: 'Centauri Carbon 2 (CC2)' });
		const [bare] = parsePrinterTypes([{ type: 'bare', name: 'Bare', capabilities: [], access_code_required: false, manufacturer: 3 }]);
		expect(bare).toMatchObject({ manufacturer: null, model: null });
	});

	it('reads the experimental flag from the server list', () => {
		const [experimental, normal, malformed] = parsePrinterTypes([
			{ type: 'moonraker', name: 'Moonraker', capabilities: [], access_code_required: false, experimental: true },
			{ type: 'cc2', name: 'CC2', capabilities: [], access_code_required: true, experimental: false },
			{ type: 'bare', name: 'Bare', capabilities: [], access_code_required: false, experimental: 'yes' }
		]);
		expect(experimental.experimental).toBe(true);
		expect(normal.experimental).toBe(false);
		expect(malformed.experimental).toBe(false);
		expect(typeExperimental(types, 'moonraker')).toBe(true);
		expect(typeExperimental(types, 'cc2')).toBe(false);
		expect(typeExperimental(types, 'unknown')).toBe(false);
	});

	it('reads labels, access-code fields and capabilities from the registry list', () => {
		expect(typeLabel(types, 'cc1')).toBe('CC1 – Centauri Carbon 1 (WebSocket/SDCP)');
		expect(typeLabel(types, 'unknown')).toBe('UNKNOWN');
		expect(typeNeedsAccessCode(types, 'cc1')).toBe(false);
		expect(typeNeedsAccessCode(types, 'cc2')).toBe(true);
		expect(typeNeedsAccessCode(types, 'moonraker')).toBe(false);
		expect(typeShowsAccessCode(types, 'cc1')).toBe(false);
		expect(typeShowsAccessCode(types, 'moonraker')).toBe(true);
		expect(typeShowsAccessCode(types, 'example')).toBe(true);
		expect(accessCodeLabel(types, 'cc2')).toBe('MQTT password');
		expect(accessCodeLabel(types, 'cc1')).toBe('Access code');
		expect(accessCodeHint(types, 'example')).toBe('From the printer');
		expect(accessCodeHint(types, 'cc1')).toBe('');
		expect(typeHasCapability(types, 'example', 'light')).toBe(false);
		expect(typeHasCapability(types, 'cc2', 'light')).toBe(true);
		expect(typeHasCapability(types, 'unknown', 'light')).toBe(false);
		expect(typeEnabled(types, 'cc1')).toBe(true);
		expect(typeEnabled(types, 'example')).toBe(false);
		expect(typeEnabled(types, 'unknown')).toBe(true);
	});
});
