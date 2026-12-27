import { describe, expect, it } from 'vitest';
import {
	canConfigureOwnChannels,
	canManageSharedChannels,
	channelDisplayState,
	channelFieldVisible,
	channelPatch,
	channelStatusLabel,
	configuredChannelCount,
	disabledPluginChannels,
	enabledPluginChannels,
	initialChannelDraft,
	visibleChannelFields,
	type NotificationChannel,
	type NotificationChannelField
} from './notification-channels';

const fields: NotificationChannelField[] = [
	{ key: 'url', type: 'url', label: 'Server', value: 'https://ntfy.sh', default: 'https://ntfy.sh' },
	{ key: 'topic', type: 'string', label: 'Topic', required: true, value: '' },
	{ key: 'token', type: 'password', label: 'Token', secret: true, set: false, value: '' },
	{ key: 'mode', type: 'choice', label: 'Mode', choices: ['simple', 'advanced'], value: 'simple' },
	{ key: 'limit', type: 'int', label: 'Limit', min: 1, max: 10, value: 5 },
	{ key: 'enabled', type: 'bool', label: 'Enabled', value: true }
];

describe('generic notification channel fields', () => {
	it('builds drafts without ever filling or echoing a stored secret', () => {
		const secretField: NotificationChannelField = {
			key: 'token', type: 'password', label: 'Token', secret: true, set: true, value: 'stored-secret'
		};
		const draft = initialChannelDraft([...fields, secretField]);
		expect(draft).toEqual({
			url: 'https://ntfy.sh', topic: '', token: '', mode: 'simple', limit: '5', enabled: true
		});
		expect(JSON.stringify(draft)).not.toContain('stored-secret');
		expect(channelPatch([...fields, secretField], draft)).toEqual({ values: {}, clear: [] });
	});

	it('sends only changed public values and keeps blank secrets unchanged', () => {
		const draft = { ...initialChannelDraft(fields), topic: 'alerts', token: '' };
		expect(channelPatch(fields, draft)).toEqual({ values: { topic: 'alerts' }, clear: [] });
	});

	it('sends a typed secret and clear removes a stored one without sending the old value', () => {
		const draft = { ...initialChannelDraft(fields), token: 's3cret-value' };
		expect(channelPatch(fields, draft)).toEqual({ values: { token: 's3cret-value' }, clear: [] });
		expect(channelPatch(fields, initialChannelDraft(fields), ['token'])).toEqual({ values: {}, clear: ['token'] });
	});

	it('types numbers and validates bounds, integers and choices before the request', () => {
		const draft = { ...initialChannelDraft(fields), limit: '7' };
		expect(channelPatch(fields, draft)).toEqual({ values: { limit: 7 }, clear: [] });
		expect(() => channelPatch(fields, { ...draft, limit: '20' })).toThrow('at most 10');
		expect(() => channelPatch(fields, { ...draft, limit: '1.5' })).toThrow('whole number');
		expect(() => channelPatch(fields, { ...draft, limit: 'abc' })).toThrow('must be a number');
		expect(() => channelPatch(fields, { ...draft, mode: 'other' })).toThrow('must be one of');
	});

	it('clears an emptied optional field and sends changed booleans', () => {
		const draft = { ...initialChannelDraft(fields), url: '', enabled: false };
		expect(channelPatch(fields, draft)).toEqual({ values: { enabled: false }, clear: ['url'] });
	});

	it('honours visible_if conditions against typed values', () => {
		const withCondition: NotificationChannelField[] = [
			...fields,
			{
				key: 'extra', type: 'string', label: 'Extra', value: '', visible_if: [{ field: 'mode', equals: 'advanced' }]
			}
		];
		expect(channelFieldVisible(withCondition[6], { mode: 'simple' }, withCondition)).toBe(false);
		expect(visibleChannelFields(withCondition, { mode: 'advanced' }).map((f) => f.key)).toContain('extra');
	});
});

describe('permissions and channel states', () => {
	it('maps the shared and per-user channel permissions independently', () => {
		expect(canManageSharedChannels(['settings.manage'])).toBe(true);
		expect(canManageSharedChannels(['notify.channels'])).toBe(false);
		expect(canConfigureOwnChannels(['notify.channels'])).toBe(true);
		expect(canConfigureOwnChannels(['settings.manage'])).toBe(false);
		expect(canConfigureOwnChannels([])).toBe(false);
	});

	const channels: NotificationChannel[] = [
		{ key: 'webpush', label: 'Browser push', core: true, enabled: true, active: true },
		{ key: 'mqtt', label: 'MQTT', core: true, enabled: true, configured: true, active: true },
		{ key: 'mqtt', label: 'MQTT', core: true, enabled: true, configured: false, active: false },
		{ key: 'ntfy', label: 'ntfy', plugin_id: 'spooler.notify.ntfy', enabled: true, configured: true, active: true, fields },
		{ key: 'telegram', label: 'Telegram', plugin_id: 'spooler.notify.telegram', enabled: false, fields },
		{ key: 'webhook', label: 'Webhook', plugin_id: 'spooler.notify.webhook', enabled: true, configured: false, active: false, fields },
		{ key: 'discord', label: 'Discord', plugin_id: 'spooler.notify.discord', enabled: true, configured: true, active: false, fields },
		{ key: 'org.example.chat', label: 'Chat', plugin_id: 'org.example.chat', enabled: false, fields }
	];

	it('only renders enabled plugin channel cards and lists disabled ones for the hint', () => {
		expect(enabledPluginChannels(channels).map((c) => c.key)).toEqual(['ntfy', 'webhook', 'discord']);
		expect(disabledPluginChannels(channels).map((c) => c.key)).toEqual(['telegram', 'org.example.chat']);
	});

	it('shows disabled, unconfigured, on and off states from metadata', () => {
		expect(channelDisplayState(channels[3])).toBe('on');
		expect(channelDisplayState(channels[4])).toBe('disabled');
		expect(channelDisplayState(channels[5])).toBe('unconfigured');
		expect(channelDisplayState(channels[6])).toBe('off');
		expect(channelDisplayState(channels[1])).toBe('on');
		expect(channelDisplayState(channels[2])).toBe('unconfigured');
		expect(channelStatusLabel(channels[4])).toBe('Disabled');
		expect(channelStatusLabel(channels[5])).toBe('Not set up');
		expect(channelStatusLabel(channels[6])).toBe('Off');
		expect(channelStatusLabel(channels[3])).toBe('On');
	});

	it('counts active configured channels including core', () => {
		expect(configuredChannelCount(channels.slice(0, 5))).toBe(3);
	});
});
