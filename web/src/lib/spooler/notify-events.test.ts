import { describe, expect, it } from 'vitest';
import {
	EVENT_GROUPS,
	EVENT_PRESETS,
	IMPORTANT_EVENT_KEYS,
	applyPreset,
	presetDescription,
	presetOf,
	type EventChoice,
	type EventPreset
} from './notify-events';

const keys = ['finished', 'layer', 'started', 'paused', 'nozzle_printing', 'error', 'filament_runout', 'spaghetti', 'offline', 'service', 'requests'];
const choices = (enabled: string[], extra: Record<string, unknown> = {}): Record<string, EventChoice & Record<string, unknown>> =>
	Object.fromEntries(keys.map((k) => [k, { enabled: enabled.includes(k), ...(extra[k] ?? {}) }]));

describe('notification event presets', () => {
	it('offers Important only and Everything, with every important key in the catalogue', () => {
		expect(EVENT_PRESETS).toEqual([
			{ key: 'important', label: 'Important only' },
			{ key: 'everything', label: 'Everything' }
		]);
		const known = new Set(EVENT_GROUPS.flatMap((g) => g.events.map((e) => e.key)));
		for (const key of IMPORTANT_EVENT_KEYS) expect(known.has(key), key).toBe(true);
	});

	it('applies Important only and Everything without disturbing photo or parameter choices', () => {
		const events = choices([], {
			finished: { image: true },
			layer: { layer: 12, image: false },
			offline: { minutes: 15 }
		});
		applyPreset(events, keys, 'important');
		expect(keys.filter((k) => events[k].enabled)).toEqual(keys.filter((k) => IMPORTANT_EVENT_KEYS.includes(k)));
		expect(events.finished.image).toBe(true);
		expect(events.layer).toEqual({ enabled: false, layer: 12, image: false });
		expect(events.offline.minutes).toBe(15);
		expect(presetOf(events, keys)).toBe('important');

		applyPreset(events, keys, 'everything');
		expect(keys.every((k) => events[k].enabled)).toBe(true);
		expect(presetOf(events, keys)).toBe('everything');
	});

	it('reports a custom mix after an individual toggle and leaves it alone', () => {
		const events = choices([]);
		applyPreset(events, keys, 'important');
		events.started.enabled = true;
		expect(presetOf(events, keys)).toBe('custom');
		const before = structuredClone(events);
		applyPreset(events, keys, 'custom');
		expect(events).toEqual(before);
		expect(presetDescription('custom', [])).toContain('individual');
	});

	it('describes a preset by the events the person can see', () => {
		const seen = EVENT_GROUPS.flatMap((g) => g.events).filter((e) => ['finished', 'layer', 'error', 'service'].includes(e.key));
		expect(presetDescription('important', seen)).toBe('Print complete, print error and service due.');
		expect(presetDescription('everything', seen)).toBe('Every event below.');
		expect(presetDescription('everything', seen, true)).toBe('Every event below, and the plugin events.');
	});

	it('matches presets only against the events a person can see', () => {
		const visible = ['finished', 'layer', 'started', 'paused', 'error', 'filament_runout', 'spaghetti', 'offline', 'service'];
		const events = choices(visible.filter((k) => IMPORTANT_EVENT_KEYS.includes(k)));
		const preset: EventPreset = presetOf(events, visible);
		expect(preset).toBe('important');
	});

	it('includes plugin event switches in the presets', () => {
		const events = choices([]);
		const extra = [{ enabled: true }, { enabled: false }];
		applyPreset(events, keys, 'important', extra);
		expect(extra).toEqual([{ enabled: false }, { enabled: false }]);
		expect(presetOf(events, keys, extra)).toBe('important');
		applyPreset(events, keys, 'everything', extra);
		expect(extra).toEqual([{ enabled: true }, { enabled: true }]);
		expect(presetOf(events, keys, extra)).toBe('everything');
		extra[0].enabled = false;
		expect(presetOf(events, keys, extra)).toBe('custom');
	});
});
