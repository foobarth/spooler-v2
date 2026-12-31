import { describe, expect, it } from 'vitest';
import type { Printer, Spool } from './models';
import type { PrinterTypeInfo } from './printer-types';
import { ago, autoOffCanArm, badgeText, cameraSrc, doneAt, readyText, duration, timeLeft, layersText, paceText, effectiveSpeed, filament, fullName, isActive, isPaused, isPrinting, isStale, lastPrint, model, needsMidPrintChoice, fileEvents, fileEventTitle, nextEventText, shortEventText, nozzlePowerRisk, offlineText, pauses, powerButtonHint, reasonText, shortName, singleSpool, slots, speed, stateOf, swatchInk, tempView, vendor, type LastPrintEntry } from './view';

// A printer as Spooler's to_dict() sends it, with only what a test changes given.
const printer = (over: Partial<Printer> = {}): Printer => ({
	id: 'p1',
	name: 'CC2',
	printer_type: 'cc2',
	connected: true,
	state: 'idle',
	firmware_version: 'V1.1.25',
	attrs: { MachineName: 'Centauri Carbon 2' },
	camera_url: 'http://192.0.2.10:8080/mjpeg',
	camera_connected: null,
	filename: '',
	progress: 0,
	layer: null,
	total_layer: null,
	time_remaining: null,
	time_elapsed: 0,
	server_time: 1_800_000_000,
	filament_g: null,
	filament_mm: null,
	filament_planned_g: null,
	gcode_pauses: null,
	nozzle_temp: null,
	nozzle_target: null,
	bed_temp: null,
	bed_target: null,
	chamber_temp: null,
	chamber_target: null,
	tray_slots: 0,
	canvas: null,
	tray_spools: [],
	status: {},
	...over
});

const spool = (over: Partial<Spool> = {}): Spool => ({
	id: 1,
	location: null,
	remaining_weight: 650,
	initial_weight: 1000,
	filament: { name: 'PETG Rapid Black', material: 'PETG', color_hex: '3f3f46', vendor: { name: 'Elegoo' } },
	...over
});

describe('state', () => {
	it('labels a known state, and falls back to Unknown', () => {
		expect(stateOf(printer({ state: 'printing' })).label).toBe('Printing');
		expect(stateOf(printer({ state: 'something-new' })).label).toBe('Unknown');
	});

	it('says why a printer is offline, and falls back to plain offline', () => {
		expect(offlineText(printer({ connected: false, offline_reason: 'refused' }))).toBe(
			'Printer offline — connection refused'
		);
		expect(offlineText(printer({ connected: false, offline_reason: 'silent' }))).toBe(
			'Printer offline — stopped reporting'
		);
		expect(offlineText(printer({ connected: false, offline_reason: 'something-new' }))).toBe('Printer offline');
		expect(offlineText(printer({ connected: false }))).toBe('Printer offline');
		expect(offlineText(printer({ connected: true, offline_reason: 'refused' }))).toBe('');
	});

	it('counts a pause as an active print, but not as printing', () => {
		const p = printer({ state: 'paused' });
		expect(isActive(p)).toBe(true);
		expect(isPaused(p)).toBe(true);
		expect(isPrinting(p)).toBe(false);
	});

	it('does not count a finished print as active', () => {
		for (const state of ['complete', 'cancelled', 'error', 'idle', 'offline']) expect(isActive(printer({ state }))).toBe(false);
	});

	it('asks only when a different spool is linked to the active tray during a print', () => {
		const p = printer({ state: 'printing', canvas: { active_tray: 0, trays: [] } });
		expect(needsMidPrintChoice(p, 0, 1, 2)).toBe(true);
		expect(needsMidPrintChoice(p, 0, 1, 1)).toBe(false);
		expect(needsMidPrintChoice(p, 1, 1, 2)).toBe(false);
		expect(needsMidPrintChoice(p, 0, null, 2)).toBe(false);
		expect(needsMidPrintChoice(printer({ state: 'idle', canvas: { active_tray: 0, trays: [] } }), 0, 1, 2)).toBe(false);
	});
});

describe('the power button', () => {
	it('explains auto-off when enabled, pending, or locked during a print', () => {
		expect(powerButtonHint('on', null, false, null, false)).toBe('on');
		expect(powerButtonHint('on', null, true, 5, false)).toBe('on · switches off 5 min after the nozzle cools');
		expect(powerButtonHint('on', null, true, 5, false, true)).toBe('on · switches off 5 min after the nozzle cools (quiet hours only)');
		expect(powerButtonHint('unknown', 'armed', true, 8, false)).toBe('state unknown · will switch off once the nozzle has cooled');
		expect(powerButtonHint('on', 'cooling', true, 8, false)).toBe('on · switching off after the cooldown');
		expect(powerButtonHint('on', 'switching_off', true, 8, false)).toBe('on · switching off now');
		expect(powerButtonHint('on', null, true, 5, true)).toBe('on · stop the print before switching the power off');
	});
});

describe('power safety helpers', () => {
	it('treats missing, offline or stale nozzle temperatures as not known to be cool', () => {
		expect(nozzlePowerRisk(112, true, false, 50)).toBe('hot');
		expect(nozzlePowerRisk(28, true, false, 50)).toBe('cool');
		expect(nozzlePowerRisk(null, true, false, 50)).toBe('unknown');
		expect(nozzlePowerRisk(28, false, false, 50)).toBe('unknown');
		expect(nozzlePowerRisk(28, true, true, 50)).toBe('unknown');
	});

	it('only promises auto-off when the mode can arm', () => {
		expect(autoOffCanArm(false, 'always', undefined)).toBe(false);
		expect(autoOffCanArm(true, undefined, undefined)).toBe(true);
		expect(autoOffCanArm(true, 'always', false)).toBe(true);
		expect(autoOffCanArm(true, 'quiet_hours', false)).toBe(false);
		expect(autoOffCanArm(true, 'quiet_hours', true)).toBe(true);
		expect(autoOffCanArm(true, 'quiet_hours', undefined)).toBe(false);
	});
});

describe('the status badge', () => {
	it('shows a printer-reported filament change instead of printing or paused', () => {
		expect(badgeText(printer({ state: 'printing', phase: 'Filament change' }))).toBe('Filament change');
		expect(badgeText(printer({ state: 'printing', phase: 'Loading filament' }))).toBe('Filament change');
		expect(badgeText(printer({ state: 'paused', phase: 'Filament change' }))).toBe('Filament change');
		expect(badgeText(printer({ state: 'paused', phase: 'Unloading filament' }))).toBe('Filament change');
	});

	it('keeps other phases and the precise preparing label', () => {
		expect(badgeText(printer({ state: 'printing', phase: 'Heating nozzle' }))).toBe('Heating nozzle');
		expect(badgeText(printer({ state: 'preparing', phase: 'Loading filament' }))).toBe('Loading filament');
		expect(badgeText(printer({ state: 'printing', phase: null }))).toBe('Printing');
	});
});

describe('duration', () => {
	it.each([
		[0, '0m'],
		[59, '<1m'],
		[300, '5m'],
		[4980, '1h 23m'],
		[null, '0m'],
		[-5, '0m']
	])('%s s is %s', (s, out) => expect(duration(s as number | null)).toBe(out));
});

describe('doneAt', () => {
	it('counts from when Spooler sent the payload, not from now', () => {
		const p = printer({ state: 'printing', server_time: 1_800_000_000, time_remaining: 3600 });
		const expected = new Date((1_800_000_000 + 3600) * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
		expect(doneAt(p, 1_800_000_000)).toBe(`Done ~${expected}`);
	});

	it('says nothing when nothing is printing or no estimate is known', () => {
		expect(doneAt(printer({ state: 'complete', time_remaining: 60 }))).toBeNull();
		expect(doneAt(printer({ state: 'printing', time_remaining: 0 }))).toBeNull();
	});
});

describe('the time to get ready (#315)', () => {
	const warmup = { levelled: 510, plain: 100, any: 480, left_s: 300, finish_in_s: 3300 };

	it('counts the rest of the warm-up and the whole print while it gets ready', () => {
		expect(timeLeft(printer({ state: 'preparing', time_remaining: 3000, warmup }))).toBe(3300);
		const p = printer({ state: 'preparing', server_time: 1_800_000_000, time_remaining: 3000, warmup });
		const expected = new Date((1_800_000_000 + 3300) * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
		expect(doneAt(p, 1_800_000_000)).toBe(`Done ~${expected}`);
	});

	it('leaves the time alone once the printer’s clock runs', () => {
		const printing = { ...warmup, left_s: null, finish_in_s: null };
		expect(timeLeft(printer({ state: 'printing', time_remaining: 3000, warmup: printing }))).toBe(3000);
	});

	it('tells the start dialog what getting ready adds, with or without levelling', () => {
		expect(readyText(printer({ warmup }), true)).toBe('+ ~9m to get ready');
		expect(readyText(printer({ warmup }), false)).toBe('+ ~2m to get ready');
		// A kind with too few prints says nothing: it never borrows the other kind's time (#325).
		expect(readyText(printer({ warmup: { ...warmup, plain: null } }), false)).toBeNull();
		expect(readyText(printer({ warmup: { ...warmup, levelled: null } }), true)).toBeNull();
		// A learned 0 is a time, not "unknown".
		expect(readyText(printer({ warmup: { ...warmup, plain: 0 } }), false)).toBe('+ under a minute to get ready');
		expect(readyText(printer({ warmup: { levelled: null, plain: null, any: null, left_s: null, finish_in_s: null } }), true)).toBeNull();
		expect(readyText(printer({}), true)).toBeNull();
	});
});

describe('the file-based time left (#158)', () => {
	const eta = { remaining_s: 1200, pace: 1.08, pause_in_s: { '95': 500 } };

	it('prefers the file’s figure over the printer’s, which can jump', () => {
		expect(timeLeft(printer({ state: 'printing', time_remaining: 4000, eta }))).toBe(1200);
		expect(timeLeft(printer({ state: 'printing', time_remaining: 4000, eta: null }))).toBe(4000);
	});

	it('finishes by the file’s figure', () => {
		const p = printer({ state: 'printing', server_time: 1_800_000_000, time_remaining: 4000, eta });
		const expected = new Date((1_800_000_000 + 1200) * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
		expect(doneAt(p, 1_800_000_000)).toBe(`Done ~${expected}`);
	});

	it('words the pace against the slicer’s plan', () => {
		expect(paceText(printer({ eta }))).toBe('8 % behind');
		expect(paceText(printer({ eta: { ...eta, pace: 0.9 } }))).toBe('10 % ahead');
		expect(paceText(printer({ eta: { ...eta, pace: 1.03 } }))).toBe('on schedule');
		expect(paceText(printer({ eta: null }))).toBeNull();
	});

	it('times the next pause by the file’s figure', () => {
		const p = printer({ total_layer: 150, gcode_pauses: [{ layer: 18, pct: 29 }, { layer: 95, pct: 72 }],
			state: 'printing', layer: 20, progress: 30, time_remaining: 7000, eta });
		expect(pauses(p).next).toMatchObject({ layer: 96, eta: 500, z: null });
	});
});

describe('model and camera', () => {
	const types: PrinterTypeInfo[] = [
		{
			type: 'cc2', name: 'CC2 – Centauri Carbon 2 (MQTT)', capabilities: [],
			access_code_required: true, builtin: false, manufacturer: 'Elegoo', model: 'Centauri Carbon 2 (CC2)'
		}
	];

	it('names the machine and its firmware', () => {
		expect(model(printer())).toBe('Centauri Carbon 2');   // the firmware only shows untested
		expect(model(printer({ attrs: { Model: 'Centauri Carbon 2' } }))).toBe('Centauri Carbon 2');
		expect(fullName(printer())).toBe('Centauri Carbon 2');
		expect(fullName(printer(), types)).toBe('Elegoo Centauri Carbon 2');
		expect(fullName(printer({ attrs: {} }))).toBe('CC2');   // no vendor on a bare type fallback
		expect(fullName(printer({ attrs: { Model: 'Voron 2.4' }, printer_type: 'moonraker' }))).toBe('Voron 2.4');
		expect(shortName(printer())).toBe('Centauri Carbon 2');
		expect(shortName(printer({ attrs: { Model: 'Voron 2.4' }, printer_type: 'moonraker' }))).toBe('Voron 2.4');
		expect(model(printer({ attrs: {}, firmware_version: null }))).toBe('CC2');
	});

	it('takes the vendor and model from driver metadata when the protocol has none', () => {
		const bare = printer({ attrs: {} });
		expect(model(bare, types)).toBe('Centauri Carbon 2 (CC2)');
		expect(vendor(bare, types)).toBe('Elegoo');
		expect(fullName(bare, types)).toBe('Elegoo Centauri Carbon 2 (CC2)');
		expect(vendor(bare)).toBe('');
	});

	it('goes through Spooler for the camera, only while it can work', () => {
		expect(cameraSrc(printer({ id: 'a b' }))).toBe('/api/camera/a%20b');
		expect(cameraSrc(printer({ connected: false }))).toBeNull();
		expect(cameraSrc(printer({ camera_connected: false }))).toBeNull();
		expect(cameraSrc(printer({ camera_url: null }))).toBeNull();
	});
});

describe('filament and speed', () => {
	it('shows used against planned when the slicer planned it', () => {
		expect(filament(printer({ filament_g: 10.64, filament_planned_g: 25.6 }))).toBe('10.6 / 25.6 g');
		expect(filament(printer({ filament_g: 3 }))).toBe('~3.0 g');
		expect(filament(printer({ filament_g: 10.64, filament_planned_g: 25.6, filament_mm: 3560 }))).toBe('3.56 m, 10.6 / 25.6 g');
		expect(filament(printer())).toBeNull();
	});

	it('marks an estimate, for a printer that reports no extrusion counter', () => {
		expect(filament(printer({ filament_g: 14.94, filament_planned_g: 122.8, filament_mm: 4950, filament_estimated: true }))).toBe('~4.95 m, ~14.9 / 122.8 g');
	});

	it('reads the canonical speed factor, and null when unknown', () => {
		expect(speed(printer({ speed_factor: 130 }))).toBe(130);
		expect(speed(printer({ speed_factor: 50.6 }))).toBe(51);
		expect(speed(printer({ printer_type: 'cc2', status: { SpeedFactor: 130 } }))).toBeNull();
		expect(speed(printer({ status: { PrintInfo: { PrintSpeedPct: 50 } } }))).toBeNull();
		expect(speed(printer({ status: {} }))).toBeNull();
	});

	it('applies the speed factor to the move speed the printer reports', () => {
		// The firmware's PrintSpeed is the move's feed before the factor: 80 mm/s at 160 % is 128.
		expect(effectiveSpeed(printer({ speed_factor: 160, status: { PrintSpeed: 80 } }))).toBe(128);
		expect(effectiveSpeed(printer({ speed_factor: 75, status: { PrintSpeed: 80 } }))).toBe(60);
		expect(effectiveSpeed(printer({ status: { SpeedFactor: 100 } }))).toBeNull();
		expect(effectiveSpeed(printer({ speed_factor: 100 }))).toBeNull();
		expect(effectiveSpeed(printer({ status: { PrintSpeed: 80 } }))).toBeNull();
	});

});

describe('null values are formatted as unknown, never as zero', () => {
	it('formats layers with a dash where unknown, keeping a reported zero', () => {
		expect(layersText({ layer: null, total_layer: 40 })).toBe('— / 40');
		expect(layersText({ layer: 0, total_layer: 40 })).toBe('0 / 40');
		expect(layersText({ layer: null, total_layer: null })).toBe('— / —');
	});

	it('has no time left or finish time while the printer has not reported one', () => {
		expect(timeLeft(printer({ state: 'printing' }))).toBeNull();
		expect(doneAt(printer({ state: 'printing', server_time: 1_800_000_000 }), 1_800_000_000)).toBeNull();
	});

	it('does not turn a null filament figure into 0 g', () => {
		expect(filament(printer())).toBeNull();
		expect(filament(printer({ filament_g: 0 }))).toContain('0.0 g');
	});
});

describe('Canvas slots', () => {
	const canvas = {
		active_tray: 2,
		trays: [
			{ id: 0, status: 1, material: 'PETG', name: null, brand: null, color: '#000000' },
			{ id: 2, status: 2, material: 'PLA', name: null, brand: null, color: '#ff0000' },
			{ id: 3, status: 0, material: '', name: null, brand: null, color: null }
		]
	};
	const linked = [{ tray_id: 0, spool_id: 8, name: 'Elegoo PETG Purple', vendor: 'Elegoo', material: 'PETG', color_hex: '#603BA0', remaining_g: 291.4, total_g: 1000, remaining_pct: 29, link_status: 'ok' }];

	it('joins every slot with its linked spool, and marks the active one', () => {
		const s = slots(printer({ tray_slots: 4, canvas, tray_spools: linked }));
		expect(s).toHaveLength(4);
		expect(s[0]).toMatchObject({ n: 1, material: 'PETG', grams: 291, pct: 29, color: '#000000', active: false, empty: false });
		expect(s[2]).toMatchObject({ n: 3, material: 'PLA', name: 'No spool linked', unlinked: true, active: true, empty: false });
		expect(s[3]).toMatchObject({ n: 4, name: 'Empty', empty: true, color: null });
		expect(s[2].color).toBe('#ff0000');
	});

	it('shows the printer\'s material and color on a linked slot, and the spool\'s when offline', () => {
		// The linked spool is purple; the printer reports the slot as black (a preset color).
		// What is in the slot is the printer's record; the link only says which spool it is.
		expect(slots(printer({ tray_slots: 4, canvas, tray_spools: linked }))[0]).toMatchObject({ material: 'PETG', color: '#000000' });
		// No Canvas report: the link is what is left, so its own values stand in.
		expect(slots(printer({ connected: false, tray_slots: 4, canvas: null, tray_spools: linked }))[0]).toMatchObject({ material: 'PETG', color: '#603BA0' });
	});

	it('keeps the slots from the links while the printer is offline', () => {
		const s = slots(printer({ connected: false, tray_slots: 4, canvas: null, tray_spools: linked }));
		expect(s).toHaveLength(4);
		expect(s[0].material).toBe('PETG');
		// Without a Canvas report, an unlinked slot is unknown, not empty.
		expect(s[1]).toMatchObject({ name: 'Not linked', empty: false });
	});

	it('asks on a slot that several spools match, with the slot\'s own color', () => {
		const s = slots(printer({ tray_slots: 4, canvas, tray_spools: linked, tray_choices: { '0': [8, 12] } }));
		// The linked spool's grams stay: it may well be one of the candidates.
		expect(s[0]).toMatchObject({ n: 1, material: 'PETG', grams: 291, color: '#000000', name: 'Which spool?', ask: [8, 12] });
		expect(s[2].ask).toBeUndefined();
	});

	it('flags a loaded slot with no spool linked, but not an empty or unreported one', () => {
		const unloaded = { ...canvas, trays: canvas.trays.map((t) => (t.id === 2 ? { ...t, status: 0 } : t)) };
		const s = slots(printer({ tray_slots: 4, canvas: unloaded, tray_spools: linked }));
		expect(s[2]).toMatchObject({ name: 'Empty', empty: true });
		expect(s[2].unlinked).toBeUndefined();
		expect(s[1].unlinked).toBeUndefined();
		expect(s[0].unlinked).toBeUndefined();
	});

	it('shows an empty slot as empty, even when a spool is still linked', () => {
		// The printer keeps the last slot record after a spool is pulled; the link is
		// bookkeeping for the deduction, not proof that the spool is there.
		const emptied = { ...canvas, trays: canvas.trays.map((t) => (t.id === 0 ? { ...t, status: 0 } : t)) };
		const s = slots(printer({ tray_slots: 4, canvas: emptied, tray_spools: linked }));
		expect(s[0]).toMatchObject({ n: 1, material: '', name: 'Empty', empty: true, color: null });
		expect(s[0].grams).toBeNull();
	});

	it('shows no slots on a printer without a Canvas', () => {
		expect(slots(printer({ tray_slots: 4, canvas: null, tray_spools: [] }))).toEqual([]);
		expect(slots(printer({ tray_slots: 0 }))).toEqual([]);
	});
});

describe('singleSpool', () => {
	it("finds the Spoolman spool located at the printer, by name or id", () => {
		expect(singleSpool(printer({ name: 'CC1' }), [spool({ location: 'CC1' })])).toMatchObject({
			material: 'PETG',
			grams: 650,
			pct: 65,
			color: '#3f3f46',
			name: 'Elegoo PETG Rapid Black'
		});
		expect(singleSpool(printer({ id: 'p9' }), [spool({ location: 'p9' })])).not.toBeNull();
	});

	it('skips archived spools and spools elsewhere', () => {
		expect(singleSpool(printer({ name: 'CC1' }), [spool({ location: 'CC1', archived: true }), spool({ location: 'Shelf' })])).toBeNull();
	});
});

describe('reasonText', () => {
	it('names a pause the file planned, without "not yet identified"', () => {
		const r = reasonText({ kind: 'pause', initiated_by: 'gcode', category: 'unknown' });
		expect(r).toEqual({ title: 'Paused', by: 'planned in the g-code', detail: '' });
	});

	it('still says "not yet identified" when the source is unknown', () => {
		const r = reasonText({ kind: 'pause', initiated_by: 'unknown', category: 'unknown' });
		expect(r.by).toBe('from printer screen, app, or unknown source');
		expect(r.detail).toBe('Reason not yet identified');
	});
});

describe('pauses', () => {
	// The file from #168: 150 layers, slow first layers, so a pause after layer 18
	// is at 29 % of the time (the slicer's M73 P) but only 12 % of the layers.
	const file = { total_layer: 150, gcode_pauses: [{ layer: 18, pct: 29 }, { layer: 95, pct: 72 }] };

	it('places a pause on the first layer (layer 0) when the file has a time position', () => {
		const pz = pauses(printer({ total_layer: 10, gcode_pauses: [{ layer: 0, pct: 12 }], state: 'printing', layer: 0, progress: 5, time_remaining: 1000 }));
		expect(pz.ticks.map((t) => t.at)).toEqual([12]);
		// Still next until the printer reaches layer 1.
		expect(pz.next).toMatchObject({ layer: 1 });
	});

	it('places the marks by the slicer’s time position when the file has one', () => {
		expect(pauses(printer({ ...file, state: 'printing', layer: 5, progress: 10, time_remaining: 3600 })).ticks.map((t) => t.at)).toEqual([29, 72]);
	});

	it('finds the next pause by time, and shares the time left by time position', () => {
		const pz = pauses(printer({ ...file, state: 'printing', layer: 20, progress: 30, time_remaining: 7000 }));
		expect(pz.next).toMatchObject({ layer: 96, eta: 4200, z: null }); // 7000 × (72 − 30) / (100 − 30)
	});

	it('falls back to the layer share when the file has no time position', () => {
		const pz = pauses(printer({ total_layer: 200, gcode_pauses: [{ layer: 50 }], state: 'printing', layer: 10, progress: 4, time_remaining: 1900 }));
		expect(pz.ticks.map((t) => t.at)).toEqual([25]);
		expect(pz.next).toMatchObject({ layer: 51, eta: 400, z: null }); // 1900 × (50 − 10) / (200 − 10)
	});

	it('treats a pct the server sent as null as no time position', () => {
		const pz = pauses(printer({ total_layer: 200, gcode_pauses: [{ layer: 50, z: null, pct: null }], state: 'printing', layer: 10, progress: 4, time_remaining: 1900 }));
		expect(pz.ticks.map((t) => t.at)).toEqual([25]);
	});

	// #303: the time mark is the slicer's estimate; the printer pauses when it
	// reaches the layer. gcode_pauses count from 0, the printer's layer from 1.
	it('keeps the next pause past its time mark until the printer reaches its layer', () => {
		const pz = pauses(printer({ ...file, state: 'printing', layer: 18, progress: 31, time_remaining: 6900 }));
		expect(pz.next).toMatchObject({ layer: 19, eta: 0 });
	});

	it('moves on to the next pause once the printer is on the paused layer', () => {
		expect(pauses(printer({ ...file, state: 'paused', layer: 19, progress: 31, time_remaining: 6900 })).next).toMatchObject({ layer: 96 });
	});

	it('says when the next pause is on the clock, from the server’s time', () => {
		const now = 1_800_000_000;
		const pz = pauses(printer({ ...file, state: 'printing', layer: 20, progress: 30, time_remaining: 7000, server_time: now }), now);
		const at = new Date((now + 4200) * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
		expect(pz.next?.at).toBe(at);
	});

	it('has no next pause once the last one is behind', () => {
		expect(pauses(printer({ ...file, state: 'printing', layer: 120, progress: 80, time_remaining: 900 })).next).toBeNull();
	});
});

describe('stale data', () => {
	// last_seen and the clock are the server's: a browser clock that is off must not matter.
	const now = 1_800_000_000;
	it('flags a printing printer that has been quiet for over 30 s', () => {
		expect(isStale(printer({ state: 'printing', last_seen: now - 31 }), now)).toBe(true);
		expect(isStale(printer({ state: 'printing', last_seen: now - 5 }), now)).toBe(false);
	});
	it('gives an idle printer 2 minutes', () => {
		expect(isStale(printer({ state: 'idle', last_seen: now - 100 }), now)).toBe(false);
		expect(isStale(printer({ state: 'idle', last_seen: now - 200 }), now)).toBe(true);
	});
	it('is never stale when the printer is not connected or has no last_seen', () => {
		expect(isStale(printer({ connected: false, last_seen: now - 9999 }), now)).toBe(false);
		expect(isStale(printer({ last_seen: undefined }), now)).toBe(false);
	});
	it('says how long ago in s, m and h', () => {
		expect([ago(5), ago(200), ago(7200), ago(-4)]).toEqual(['5s ago', '3m ago', '2h ago', '0s ago']);
	});
});

describe('lastPrint', () => {
	// The idle card shows the newest finished print for its printer, in the running card's slots.
	const now = new Date(2026, 11, 14, 15, 30);
	const entry = (over: Partial<LastPrintEntry> = {}): LastPrintEntry => ({
		printer_id: 'cc2-1',
		filename: 'dragon.gcode',
		timestamp: '2026-12-14T09:40:00',
		end_state: 'complete',
		print_time_s: 5400,
		current_layer: 120,
		total_layers: 120,
		filament_g: 42.25,
		...over
	});

	it('is null when the printer has no history', () => {
		expect(lastPrint([], 'cc2-1', now)).toBeNull();
		expect(lastPrint([entry({ printer_id: 'other' })], 'cc2-1', now)).toBeNull();
	});

	it('takes the newest entry for its own printer (history is newest first)', () => {
		const older = entry({ filename: 'older.gcode', timestamp: '2026-12-13T10:00:00' });
		const other = entry({ printer_id: 'p2', filename: 'elsewhere.gcode' });
		expect(lastPrint([entry(), older, other], 'cc2-1', now)?.filename).toBe('dragon.gcode');
	});

	it('fills the three slots and the filament row', () => {
		// The time is local, so it is built the same way the card does (as doneAt's test).
		const time = new Date(2026, 11, 14, 9, 40).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
		expect(lastPrint([entry()], 'cc2-1', now)).toEqual({
			filename: 'dragon.gcode',
			result: 'Completed',
			when: time,
			elapsed: '1h 30m',
			layers: '120 / 120',
			filament: '42.3 g'
		});
	});

	it('shows the day rather than the time for an older print', () => {
		const day = new Date(2026, 11, 2).toLocaleDateString([], { month: 'short', day: 'numeric' });
		expect(lastPrint([entry({ timestamp: '2026-12-02T21:40:00' })], 'cc2-1', now)?.when).toBe(day);
	});

	it('names a cancelled or failed finish, and falls back to completed for old entries', () => {
		expect(lastPrint([entry({ end_state: 'cancelled' })], 'cc2-1', now)?.result).toBe('Cancelled');
		expect(lastPrint([entry({ end_state: 'error' })], 'cc2-1', now)?.result).toBe('Error');
		expect(lastPrint([entry({ end_state: null, completed: true })], 'cc2-1', now)?.result).toBe('Completed');
		expect(lastPrint([entry({ end_state: null, completed: false })], 'cc2-1', now)?.result).toBe('');
	});

	it('leaves slots empty instead of inventing zeros', () => {
		const bare = lastPrint([entry({ print_time_s: 0, current_layer: null, total_layers: null, filament_g: 0, timestamp: undefined })], 'cc2-1', now);
		expect(bare).toMatchObject({ elapsed: null, layers: null, filament: null, when: null, filename: 'dragon.gcode' });
	});

	it('shows an unknown current layer as a dash before a known total', () => {
		expect(lastPrint([entry({ current_layer: null, total_layers: 120 })], 'cc2-1', now)?.layers).toBe('— / 120');
		expect(lastPrint([entry({ current_layer: 0, total_layers: 120 })], 'cc2-1', now)?.layers).toBe('0 / 120');
	});
});

describe('text on a filament swatch', () => {
	it('writes white on a dark colour and black on a light one', () => {
		expect(swatchInk('000000')).toBe('#fff');
		expect(swatchInk('#1a1a1a')).toBe('#fff');
		expect(swatchInk('ffffff')).toBe('#000');
		expect(swatchInk('#f5d33f')).toBe('#000');
	});
	it('goes by luminance, not by hue', () => {
		expect(swatchInk('#0000ff')).toBe('#fff');
		expect(swatchInk('#00ff00')).toBe('#000');
	});
	it('has no opinion on a missing or malformed colour', () => {
		expect(swatchInk(null)).toBeNull();
		expect(swatchInk('')).toBeNull();
		expect(swatchInk('blue')).toBeNull();
	});
});

describe('what a spool has left during a print (#148)', () => {
	const canvas = { active_tray: 0, trays: [{ id: 0, status: 2, material: 'PETG', name: null, brand: null, color: '#000000' }] };
	const linked = [{ tray_id: 0, spool_id: 8, name: 'Elegoo PETG Purple', vendor: 'Elegoo', material: 'PETG', color_hex: '#603BA0', remaining_g: 291.4, total_g: 1000, remaining_pct: 29, link_status: 'ok' }];

	it('shows the estimate on a Canvas slot, marked as one', () => {
		const s = slots(printer({ tray_slots: 1, canvas, tray_spools: linked, spool_estimates: { '8': 211 } }))[0];
		expect(s).toMatchObject({ grams: 211, pct: 21, estimated: true });
	});

	it.each([null, {}])("shows Spoolman's weight when there is no estimate (%o)", (spool_estimates) => {
		const s = slots(printer({ tray_slots: 1, canvas, tray_spools: linked, spool_estimates }))[0];
		expect(s).toMatchObject({ grams: 291, pct: 29 });
		expect(s.estimated).toBeFalsy();
	});

	it('shows the estimate on the one spool of a printer without a Canvas, with its Low tag', () => {
		const s = singleSpool(printer({ name: 'CC1', spool_estimates: { '1': 80 } }), [spool({ location: 'CC1' })]);
		expect(s).toMatchObject({ grams: 80, pct: 8, estimated: true, low: true, none: false });
	});
});

describe('fileEvents', () => {
	// #396: one list of what the file plans, for the bar's marks and one "next" line.
	const change = { kind: 'filament_change' as const, layer: 12, z: '2.6', pct: 20, tool: 1, color: '#C12E1F', material: 'PLA' };
	const pause = { kind: 'pause' as const, layer: 26, z: '5.2', pct: 40 };
	const file = { total_layer: 150, gcode_events: [change, pause], gcode_pauses: [{ layer: 26, z: '5.2', pct: 40 }] };

	it('marks every event on the bar, a filament change in its filament’s colour', () => {
		const pl = fileEvents(printer({ ...file, state: 'printing', layer: 5, progress: 10, time_remaining: 3600 }));
		expect(pl.ticks).toEqual([
			{ at: 20, layer: 13, kind: 'filament_change', color: '#C12E1F', material: 'PLA', slot: null, spool: '' },
			{ at: 40, layer: 27, kind: 'pause', color: '', material: '', slot: null, spool: '' }
		]);
	});

	it('marks a filament change on the first layer (layer 0), not only later layers', () => {
		const first = { kind: 'filament_change' as const, layer: 0, z: '0.2', pct: 20, tool: 1, color: '#000000', material: 'PLA' };
		const pl = fileEvents(printer({ total_layer: 8, gcode_events: [first], state: 'printing', layer: 0, progress: 5, time_remaining: 1000 }));
		expect(pl.ticks).toEqual([{ at: 20, layer: 1, kind: 'filament_change', color: '#000000', material: 'PLA', slot: null, spool: '' }]);
		expect(pl.next).toMatchObject({ kind: 'filament_change', layer: 1, slot: null });
	});

	it('still marks a first-layer change without a time map at the start of the bar', () => {
		const first = { kind: 'filament_change' as const, layer: 0, tool: 1, color: '#000000', material: 'PLA' };
		const pl = fileEvents(printer({ total_layer: 8, gcode_events: [first], state: 'printing', layer: 0, progress: 0, time_remaining: 1000 }));
		expect(pl.ticks.map((t) => t.at)).toEqual([0]);
		expect(pl.next).toMatchObject({ kind: 'filament_change', layer: 1 });
		expect(shortEventText(pl.next!)).toBe('PLA at layer 1 (any moment)');
	});

	it('uses the saved slot map to name the real slot and its linked spool (or Canvas tray), not the tool number', () => {
		const pl = fileEvents(printer({
			total_layer: 8,
			state: 'printing', layer: 0, progress: 10, time_remaining: 1000,
			gcode_events: [{ kind: 'filament_change', layer: 1, pct: 30, tool: 1, material: 'PLA' }],
			slot_map: [{ t: 1, canvas_id: 0, tray_id: 2 }],
			tray_spools: [{ tray_id: 2, name: 'Elegoo PLA Black', vendor: 'Elegoo', material: 'PLA', color_hex: '#000000' }]
		}));
		expect(pl.ticks[0]).toMatchObject({ slot: 3, spool: 'Elegoo PLA Black', color: '#000000' });
		expect(pl.next).toMatchObject({ slot: 3, spool: 'Elegoo PLA Black', color: '#000000' });
		const canvas = fileEvents(printer({
			total_layer: 8,
			state: 'printing', layer: 0, progress: 10, time_remaining: 1000,
			gcode_events: [{ kind: 'filament_change', layer: 1, pct: 30, tool: 1, material: 'PLA' }],
			slot_map: [{ t: 1, canvas_id: 0, tray_id: 1 }],
			canvas: { active_tray: 0, trays: [{ id: 1, canvas_id: 0, material: 'PLA', name: 'PLA Basic', brand: 'Elegoo', color: '#C12E1F' }] }
		}));
		expect(canvas.next).toMatchObject({ slot: 2, spool: 'Elegoo PLA Basic', color: '#C12E1F' });
	});

	it('matches the Canvas tray by canvas_id and takes a missing colour or material from the tray/spool', () => {
		const pl = fileEvents(printer({
			total_layer: 8,
			state: 'printing', layer: 0, progress: 10, time_remaining: 1000,
			gcode_events: [{ kind: 'filament_change', layer: 1, pct: 30, tool: 1 }],
			slot_map: [{ t: 1, canvas_id: 1, tray_id: 1 }],
			canvas: { active_tray: 0, trays: [
				{ id: 1, canvas_id: 0, material: 'PETG', name: 'Wrong', brand: 'Other', color: '#FFFFFF' },
				{ id: 1, canvas_id: 1, material: 'PLA', name: 'PLA Basic', brand: 'Elegoo', color: 'C12E1F' }
			] }
		}));
		expect(pl.next).toMatchObject({ slot: 2, spool: 'Elegoo PLA Basic', color: '#C12E1F', material: 'PLA' });
		const spool = fileEvents(printer({
			total_layer: 8,
			state: 'printing', layer: 0, progress: 10, time_remaining: 1000,
			gcode_events: [{ kind: 'filament_change', layer: 1, pct: 30, tool: 1 }],
			slot_map: [{ t: 1, canvas_id: 0, tray_id: 2 }],
			tray_spools: [{ tray_id: 2, name: 'Black', material: 'PETG', color_hex: '#000000' }]
		}));
		expect(spool.next).toMatchObject({ slot: 3, spool: 'Black', color: '#000000', material: 'PETG' });
		expect(shortEventText(spool.next!)).toContain('Slot 3 · Black (PETG)');
		// The same tray id on two canvases cannot use the canvas-less spool link: use the Canvas tray.
		const ambiguous = fileEvents(printer({
			total_layer: 8,
			state: 'printing', layer: 0, progress: 10, time_remaining: 1000,
			gcode_events: [{ kind: 'filament_change', layer: 1, pct: 30, tool: 1 }],
			slot_map: [{ t: 1, canvas_id: 1, tray_id: 1 }],
			canvas: { active_tray: 0, trays: [
				{ id: 1, canvas_id: 0, material: 'PLA', name: 'Other', brand: 'A', color: '#FFFFFF' },
				{ id: 1, canvas_id: 1, material: 'PLA', name: 'Right', brand: 'B', color: '#000000' }
			] },
			tray_spools: [{ tray_id: 1, name: 'Linked', material: 'PLA', color_hex: '#000000' }]
		}));
		expect(ambiguous.next).toMatchObject({ slot: 2, spool: 'B Right', color: '#000000', material: 'PLA' });
	});

	it('shows no slot or spool when the print has no saved slot map (direct print or printer without slots)', () => {
		const pl = fileEvents(printer({
			total_layer: 8,
			state: 'printing', layer: 0, progress: 10, time_remaining: 1000,
			gcode_events: [{ kind: 'filament_change', layer: 1, pct: 30, tool: 1, color: '#000000', material: 'PLA' }],
			tray_spools: [{ tray_id: 1, name: 'Elegoo PLA Black', vendor: 'Elegoo', material: 'PLA', color_hex: '#000000' }]
		}));
		expect(pl.next).toMatchObject({ slot: null, spool: '', color: '#000000', material: 'PLA' });
		expect(shortEventText(pl.next!)).toBe('PLA at layer 2 (~3m)');
	});

	it('shows the nearest event of any kind next', () => {
		const pl = fileEvents(printer({ ...file, state: 'printing', layer: 5, progress: 10, time_remaining: 3600 }));
		expect(pl.next).toMatchObject({ kind: 'filament_change', layer: 13, color: '#C12E1F', material: 'PLA', eta: 400 }); // 3600 × (20 − 10) / (100 − 10)
	});

	it('moves on to the pause once the printer is past the change’s layer', () => {
		expect(fileEvents(printer({ ...file, state: 'printing', layer: 14, progress: 22, time_remaining: 3000 })).next).toMatchObject({ kind: 'pause', layer: 27 });
	});

	it('keeps a change next past its time mark until the printer reaches its layer, as a pause (#303)', () => {
		expect(fileEvents(printer({ ...file, state: 'printing', layer: 12, progress: 21, time_remaining: 3000 })).next).toMatchObject({ kind: 'filament_change', layer: 13, eta: 0 });
	});

	it('reads the pauses alone from a server that sends no events', () => {
		const pl = fileEvents(printer({ total_layer: 150, gcode_pauses: [{ layer: 26, pct: 40 }], state: 'printing', layer: 5, progress: 10, time_remaining: 3600 }));
		expect(pl.ticks.map((t) => t.kind)).toEqual(['pause']);
		expect(pl.next).toMatchObject({ kind: 'pause', layer: 27 });
	});

	it('gives a pause the same next line it had before', () => {
		const pl = fileEvents(printer({ total_layer: 150, gcode_pauses: [{ layer: 18, pct: 29 }, { layer: 95, pct: 72 }], state: 'printing', layer: 20, progress: 30, time_remaining: 7000 }));
		expect(pl.next).toMatchObject(pauses(printer({ total_layer: 150, gcode_pauses: [{ layer: 18, pct: 29 }, { layer: 95, pct: 72 }], state: 'printing', layer: 20, progress: 30, time_remaining: 7000 })).next!);
	});
});

describe('nextEventText', () => {
	const at = '14:05';
	it('says a pause as a short fact', () => {
		expect(nextEventText({ kind: 'pause', layer: 27, eta: 600, at, z: '5.2', color: '', material: '' })).toBe('Pause at layer 27 (~10m)');
	});
	it('says what a filament change changes to', () => {
		expect(nextEventText({ kind: 'filament_change', layer: 13, eta: 30, at, z: '2.6', color: '#C12E1F', material: 'PLA' })).toBe('Filament change to PLA at layer 13 (any moment)');
	});
	it('leaves out what it does not know', () => {
		expect(nextEventText({ kind: 'filament_change', layer: 13, eta: null, at: null, z: null, color: '', material: '' })).toBe('Filament change at layer 13');
	});
	it('names the slot and the filament, adding the material only when the spool name lacks it', () => {
		expect(nextEventText({ kind: 'filament_change', layer: 13, eta: 30, at, z: '2.6', color: '#000', material: 'PLA', slot: 2, spool: 'Elegoo PLA Black' })).toBe('Filament change to Slot 2, Elegoo PLA Black at layer 13 (any moment)');
		expect(nextEventText({ kind: 'filament_change', layer: 13, eta: 30, at, z: '2.6', color: '#000', material: 'PLA', slot: 2, spool: 'Black' })).toBe('Filament change to Slot 2, Black (PLA) at layer 13 (any moment)');
		expect(nextEventText({ kind: 'filament_change', layer: 13, eta: 30, at, z: '2.6', color: '#000', material: 'PLA', slot: 2, spool: '' })).toBe('Filament change to Slot 2, PLA at layer 13 (any moment)');
	});
});

describe('shortEventText and fileEventTitle', () => {
	it('shows the slot and filament on the card line', () => {
		expect(shortEventText({ kind: 'filament_change', layer: 13, eta: 600, material: 'PLA', slot: 2, spool: 'Elegoo PLA Black' })).toBe('Slot 2 · Elegoo PLA Black at layer 13 (~10m)');
		expect(shortEventText({ kind: 'filament_change', layer: 13, eta: 30, material: 'PLA', slot: 2, spool: '' })).toBe('Slot 2 · PLA at layer 13 (any moment)');
		expect(shortEventText({ kind: 'filament_change', layer: 13, eta: null, material: 'PLA', slot: null, spool: '' })).toBe('PLA at layer 13');
		expect(shortEventText({ kind: 'pause', layer: 27, eta: 600, material: '' })).toBe('Layer 27 (~10m)');
	});
	it('names the slot and filament on the progress mark', () => {
		expect(fileEventTitle({ kind: 'filament_change', layer: 13, material: 'PLA', slot: 2, spool: 'Elegoo PLA Black' })).toBe('Filament change to Slot 2, Elegoo PLA Black at layer 13');
		expect(fileEventTitle({ kind: 'pause', layer: 27, material: '' })).toBe('Pause at layer 27');
	});
});

describe('the next things a file does', () => {
	const events = [
		{ kind: 'filament_change' as const, layer: 12, pct: 20, tool: 1, color: '#C12E1F', material: 'PLA' },
		{ kind: 'pause' as const, layer: 26, pct: 40 },
		{ kind: 'filament_change' as const, layer: 99, pct: 80, tool: 1, color: '#fff', material: 'PETG' }
	];
	const at = (over: object) => fileEvents(printer({ total_layer: 150, gcode_events: events, state: 'printing', layer: 5, progress: 10, time_remaining: 3600, ...over })).upcoming;

	it('gives the two nearest, each with its own time', () => {
		expect(at({}).map((e) => [e.kind, e.layer, e.eta])).toEqual([['filament_change', 13, 400], ['pause', 27, 1200]]);
	});
	it('gives one when one is left, and none after the last', () => {
		expect(at({ layer: 40, progress: 50 }).map((e) => e.layer)).toEqual([100]);
		expect(at({ layer: 120, progress: 90 })).toEqual([]);
	});
	it('gives no time while paused: it only counts again on resume', () => {
		expect(at({ state: 'paused' }).map((e) => [e.layer, e.eta, e.at])).toEqual([[13, null, null], [27, null, null]]);
	});
});

describe('a temperature on the card', () => {
	it('says what the heater is doing', () => {
		expect(tempView(142, 220, true).note).toBe('heating to 220°');
		expect(tempView(219, 220, true).note).toBe('holding 220°');
		expect(tempView(240, 200, true).note).toBe('cooling to 200°');
		expect(tempView(24, 0, false).note).toBe('off');
		expect(tempView(96, 0, false).note).toBe('cooling, hot');
	});
	it('has its own colour while the printer is in use or heating, warns while hot, and is plain when cold', () => {
		expect(tempView(220, 220, true).tone).toBe('own');
		expect(tempView(60, 200, false).tone).toBe('own');
		expect(tempView(96, 0, false).tone).toBe('hot');
		expect(tempView(24, 0, false).tone).toBe('plain');
	});
	it('says nothing about a target or a reading the printer does not report', () => {
		expect(tempView(31, null, true)).toEqual({ tone: 'own', note: '' });
		expect(tempView(null, null, false)).toEqual({ tone: 'plain', note: '' });
	});
});
