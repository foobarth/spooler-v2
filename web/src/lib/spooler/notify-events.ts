// Notification event catalogue shared by Notifications (personal choices) and
// Shared destinations (shared events); keys match notification_settings.json.
export type EventParam = { name: string; label: string; def: number; min: number; max: number };
export type NotifyEvent = { key: string; label: string; desc: string; image?: boolean; param?: EventParam; perm?: string };
export type EventGroup = { key: string; title: string; events: NotifyEvent[] };

export const EVENT_GROUPS: EventGroup[] = [
	{
		key: 'progress', title: 'Print progress', events: [
			{ key: 'finished', label: 'Print complete', desc: 'When a print finishes or is cancelled', image: true },
			{ key: 'layer', label: 'Layer checkpoint', desc: 'When a specific layer number is reached', image: true, param: { name: 'layer', label: 'Notify at layer', def: 1, min: 1, max: 100000 } },
			{ key: 'started', label: 'Print started', desc: 'When a print begins', image: true },
			{ key: 'paused', label: 'Print paused', desc: "When a print pauses, with the cause (pauses you start from Spooler aren't announced)", image: true }
		]
	},
	{
		key: 'problems', title: 'Problems', events: [
			{ key: 'nozzle_printing', label: 'Nozzle overheat', desc: 'When the nozzle exceeds a temperature during printing', param: { name: 'threshold', label: 'Temperature (°C)', def: 260, min: 1, max: 400 } },
			{ key: 'error', label: 'Print error', desc: 'When the printer reports an error, with the cause and code when known — during a print, or a standalone run (e.g. a failed bed levelling/calibration)', image: true },
			{ key: 'filament_runout', label: 'Filament runout', desc: 'When the printer stops because filament ran out', image: true },
			{ key: 'spaghetti', label: 'Possible print failure', desc: 'When the spaghetti detector thinks a print is failing (set up under Settings → Camera & monitoring)', image: true },
			{ key: 'offline', label: 'Printer offline', desc: 'When a printer has been unreachable for a while, and when it comes back', param: { name: 'minutes', label: 'Minutes offline before notifying', def: 5, min: 1, max: 1440 } }
		]
	},
	{
		key: 'status', title: 'Reminders and status', events: [
			{ key: 'nozzle_idle', label: 'Nozzle still hot', desc: 'When the nozzle is above a set temperature while idle', param: { name: 'threshold', label: 'Temperature (°C)', def: 50, min: 1, max: 400 } },
			{ key: 'nozzle_cooled', label: 'Nozzle cooled down', desc: 'When the nozzle was hot while idle and has cooled below a set temperature — for power-off automations', param: { name: 'threshold', label: 'Temperature (°C)', def: 50, min: 1, max: 400 } },
			{ key: 'bed_cooled', label: 'Bed cooled down', desc: 'When the print bed has cooled below a set temperature — for power-off automations and safe part removal', param: { name: 'threshold', label: 'Temperature (°C)', def: 40, min: 1, max: 120 } },
			{ key: 'spool_low', label: 'Spool almost empty', desc: 'When a spool drops below a set amount of filament', param: { name: 'threshold', label: 'Remaining (g)', def: 100, min: 1, max: 5000 } },
			{ key: 'firmware', label: 'Firmware changed', desc: 'When a printer reports a different firmware version than before (and whether it is tested with Spooler)' },
			{ key: 'service', label: 'Service due', desc: 'When a service reminder in the logbook has come due (set under Service)' },
			{ key: 'auto_power_off', label: 'Switched off after cooldown', desc: "When Spooler switches a printer's plug off after a print, once the nozzle has cooled (switch it on per power button)" },
			{ key: 'requests', label: 'New print request', desc: 'When someone asks for a print (only sent to those who handle requests)', perm: 'requests.manage' }
		]
	}
];

/** The useful default for a group chat or personal alerts. */
export const IMPORTANT_EVENT_KEYS: readonly string[] = [
	'finished', 'paused', 'nozzle_printing', 'error', 'filament_runout', 'spaghetti',
	'offline', 'service'
];

export type EventPreset = 'important' | 'everything' | 'custom';
export type EventChoice = { enabled?: boolean };

export const EVENT_PRESETS: readonly { key: Exclude<EventPreset, 'custom'>; label: string }[] = [
	{ key: 'important', label: 'Important only' },
	{ key: 'everything', label: 'Everything' }
];

const IMPORTANT_SET = new Set(IMPORTANT_EVENT_KEYS);

/** Which preset the current switches match, over only the events this page shows. */
export function presetOf(events: Record<string, EventChoice>, keys: readonly string[], extra: EventChoice[] = []): EventPreset {
	if (!keys.length) return 'custom';
	if (keys.every((k) => !!events[k]?.enabled) && extra.every((e) => !!e.enabled)) return 'everything';
	return keys.every((k) => !!events[k]?.enabled === IMPORTANT_SET.has(k)) && extra.every((e) => !e.enabled)
		? 'important' : 'custom';
}

/** Apply a preset's on/off switches, keeping per-event photos and parameters untouched. */
export function applyPreset<T extends EventChoice>(
	events: Record<string, T>, keys: readonly string[], preset: EventPreset, extra: EventChoice[] = []
): void {
	if (preset === 'custom') return;
	for (const key of keys) {
		if (!events[key]) continue;
		events[key].enabled = preset === 'everything' ? true : IMPORTANT_SET.has(key);
	}
	for (const event of extra) event.enabled = preset === 'everything';
}

/** What a preset switches on, named from the events this page shows. */
export function presetDescription(preset: EventPreset, events: readonly NotifyEvent[], plugins = false): string {
	if (preset === 'important') {
		const names = events.filter((e) => IMPORTANT_SET.has(e.key)).map((e, i) => (i ? e.label[0].toLowerCase() + e.label.slice(1) : e.label));
		return `${names.length > 1 ? `${names.slice(0, -1).join(', ')} and ${names.at(-1)}` : names.join('')}.`;
	}
	if (preset === 'everything') return plugins ? 'Every event below, and the plugin events.' : 'Every event below.';
	return 'Your own mix. Pick individual events below.';
}
