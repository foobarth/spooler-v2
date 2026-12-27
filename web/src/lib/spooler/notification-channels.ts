// Generic notification channel forms: plugin channel fields come from each
// plugin's [channel] manifest; core owns built-in web push and MQTT. Secrets
// are write-only: a blank password field means "leave unchanged", never echoed.

export type VisibilityCondition = { field: string; equals?: unknown; in?: unknown[] };

export type NotificationChannelField = {
	key: string;
	type: string;
	label: string;
	help?: string;
	placeholder?: string;
	required?: boolean;
	secret?: boolean;
	fallback_shared?: boolean;
	visible_if?: VisibilityCondition[];
	choices?: string[] | null;
	min?: number | null;
	max?: number | null;
	default?: unknown;
	value?: unknown;
	set?: boolean;
	error?: string;
	min_length?: number | null;
	max_length?: number | null;
	fallback_set?: boolean;
	shared_value?: unknown;
};

export type NotificationChannel = {
	key: string;
	label: string;
	help?: string;
	user_help?: string;
	plugin_id?: string;
	plugin_name?: string;
	core?: boolean;
	source?: string;
	enabled?: boolean;
	state?: string;
	configured?: boolean;
	active?: boolean;
	fields?: NotificationChannelField[];
	shared_fields?: NotificationChannelField[];
	user_fields?: NotificationChannelField[];
};

export type ChannelValue = string | number | boolean | null;
export type ChannelDraft = Record<string, unknown>;
export type ChannelPatch = { values: Record<string, ChannelValue>; clear: string[] };

export const PERMISSION_MANAGE_SETTINGS = 'settings.manage';
export const PERMISSION_OWN_CHANNELS = 'notify.channels';

export const canManageSharedChannels = (permissions: readonly string[]): boolean =>
	permissions.includes(PERMISSION_MANAGE_SETTINGS);

export const canConfigureOwnChannels = (permissions: readonly string[]): boolean =>
	permissions.includes(PERMISSION_OWN_CHANNELS);

export const isSecretField = (field: NotificationChannelField): boolean =>
	field.secret === true || field.type === 'password';

const present = (field: NotificationChannelField, v: unknown): unknown => {
	if (v === undefined || v === null) return field.type === 'bool' ? false : '';
	return v;
};

/** The editable form value for one field (secrets never receive a value). */
export function initialFieldValue(field: NotificationChannelField): string | boolean {
	if (isSecretField(field)) return '';
	const v = present(field, field.value ?? field.default);
	if (field.type === 'bool') return Boolean(v);
	return String(v);
}

export function initialChannelDraft(fields: NotificationChannelField[]): Record<string, string | boolean> {
	return Object.fromEntries(fields.map((f) => [f.key, initialFieldValue(f)]));
}

function typed(field: NotificationChannelField, raw: unknown): ChannelValue {
	if (field.type === 'bool') return Boolean(raw);
	if (field.type === 'int' || field.type === 'float') {
		if (raw === '' || raw === null || raw === undefined) return null;
		const n = Number(raw);
		if (!Number.isFinite(n)) throw new Error(`${field.label} must be a number`);
		if (field.type === 'int' && !Number.isInteger(n)) throw new Error(`${field.label} must be a whole number`);
		if (field.min !== null && field.min !== undefined && n < field.min) throw new Error(`${field.label} must be at least ${field.min}`);
		if (field.max !== null && field.max !== undefined && n > field.max) throw new Error(`${field.label} must be at most ${field.max}`);
		return n;
	}
	if (field.type === 'choice') {
		if (raw === '' || raw === null || raw === undefined) return null;
		const value = String(raw);
		if (field.choices && field.choices.length && !field.choices.includes(value)) {
			throw new Error(`${field.label} must be one of ${field.choices.join(', ')}`);
		}
		return value;
	}
	if (raw === null || raw === undefined) return '';
	return String(raw);
}

/** visible_if: every condition must hold against the form's current values. */
export function channelFieldVisible(
	field: NotificationChannelField,
	values: Record<string, unknown>,
	fields: NotificationChannelField[] = []
): boolean {
	const valueOf = (key: string) => {
		const other = fields.find((x) => x.key === key);
		return other ? typed(other, values[key]) : values[key];
	};
	return (field.visible_if ?? []).every((c) =>
		c.in !== undefined ? c.in.includes(valueOf(c.field)) : valueOf(c.field) === c.equals
	);
}

export function visibleChannelFields(
	fields: NotificationChannelField[],
	values: Record<string, unknown>
): NotificationChannelField[] {
	return fields.filter((f) => channelFieldVisible(f, values, fields));
}

/**
 * Build the PATCH body for one channel form:
 * - only changed public values are sent;
 * - a blank secret is omitted (unchanged), a typed one is sent;
 * - clearing a stored non-secret or secret goes in `clear`, unless a new value is typed;
 * - numbers are typed and validated against min/max before the request.
 */
export function channelPatch(
	fields: NotificationChannelField[],
	draft: ChannelDraft,
	clear: string[] = []
): ChannelPatch {
	const values: Record<string, ChannelValue> = {};
	const clears: string[] = [];
	const explicit = new Set(clear);
	for (const field of fields) {
		const key = field.key;
		const raw = draft[key];
		if (isSecretField(field)) {
			const typedSecret = typeof raw === 'string' && raw !== '';
			if (typedSecret) values[key] = raw;
			else if (explicit.has(key)) clears.push(key);
			continue;
		}
		if (explicit.has(key)) {
			// A keyed clear wins unless the user entered a new value afterwards.
			const current = typed(field, raw);
			const original = typed(field, initialFieldValue(field));
			if (current === original || current === '' || current === null) {
				clears.push(key);
				continue;
			}
		}
		const value = typed(field, raw);
		const original = typed(field, initialFieldValue(field));
		if (value === original) continue;
		if (value === '' || value === null) clears.push(key);
		else values[key] = value;
	}
	const clearOut = [...new Set(clears)].filter((key) => !(key in values));
	return { values, clear: clearOut };
}

export function patchEmpty(patch: ChannelPatch): boolean {
	return Object.keys(patch.values).length === 0 && patch.clear.length === 0;
}

/** Enabled plugin channel cards for the shared settings page. */
export function enabledPluginChannels(channels: NotificationChannel[]): NotificationChannel[] {
	return channels.filter((c) => !c.core && !!c.plugin_id && c.enabled !== false && (c.fields?.length ?? 0) > 0);
}

export function disabledPluginChannels(channels: NotificationChannel[]): NotificationChannel[] {
	return channels.filter((c) => !c.core && !!c.plugin_id && c.enabled === false);
}

export function coreChannel(channels: NotificationChannel[], key: string): NotificationChannel | undefined {
	return channels.find((c) => c.core && c.key === key);
}

export function configuredChannelCount(channels: NotificationChannel[]): number {
	return channels.filter((c) => c.active && (c.core ? c.enabled !== false : c.configured)).length;
}

export type ChannelDisplayState = 'disabled' | 'unconfigured' | 'on' | 'off';

export type ChannelStateInput = {
	key?: string;
	enabled?: boolean;
	configured?: boolean;
	active?: boolean;
	core?: boolean;
};

/** UI state of one channel card from its manifest/API metadata. */
export function channelDisplayState(channel: ChannelStateInput): ChannelDisplayState {
	if (channel.enabled === false) return 'disabled';
	if (channel.core) {
		if (channel.key === 'mqtt' && channel.configured === false) return 'unconfigured';
		return channel.active === false ? 'off' : 'on';
	}
	if (channel.configured === false) return 'unconfigured';
	return channel.active === false ? 'off' : 'on';
}

export function channelStatusLabel(channel: ChannelStateInput): string {
	switch (channelDisplayState(channel)) {
		case 'disabled':
			return 'Disabled';
		case 'unconfigured':
			return 'Not set up';
		case 'on':
			return 'On';
		case 'off':
			return 'Off';
	}
}
