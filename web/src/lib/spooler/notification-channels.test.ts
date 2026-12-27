import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
	channelFieldVisible,
	channelPatch,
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
	{ key: 'limit', type: 'int', label: 'Limit', min: 1, max: 10, value: 5 }
];

describe('generic notification channel fields', () => {
	it('builds drafts without ever filling a secret', () => {
		const draft = initialChannelDraft(fields);
		expect(draft).toEqual({ url: 'https://ntfy.sh', topic: '', token: '', mode: 'simple', limit: '5' });
		expect(channelPatch(fields, draft).clear).toEqual([]);
	});

	it('sends only changed public values and keeps blank secrets unchanged', () => {
		const draft = { ...initialChannelDraft(fields), topic: 'alerts', token: '' };
		expect(channelPatch(fields, draft)).toEqual({ values: { topic: 'alerts' }, clear: [] });
	});

	it('sends a typed secret and clear removes a stored one', () => {
		const draft = { ...initialChannelDraft(fields), token: 's3cret-value' };
		expect(channelPatch(fields, draft)).toEqual({ values: { token: 's3cret-value' }, clear: [] });
		expect(channelPatch(fields, initialChannelDraft(fields), ['token'])).toEqual({ values: {}, clear: ['token'] });
	});

	it('types numbers and validates bounds before the request', () => {
		const draft = { ...initialChannelDraft(fields), limit: '7' };
		expect(channelPatch(fields, draft)).toEqual({ values: { limit: 7 }, clear: [] });
		expect(() => channelPatch(fields, { ...draft, limit: '20' })).toThrow('at most 10');
		expect(() => channelPatch(fields, { ...draft, limit: 'abc' })).toThrow('must be a number');
	});

	it('clears an emptied optional field rather than sending an empty value', () => {
		const draft = { ...initialChannelDraft(fields), url: '' };
		expect(channelPatch(fields, draft)).toEqual({ values: {}, clear: ['url'] });
	});

	it('honours visible_if conditions against typed values', () => {
		const withCondition: NotificationChannelField[] = [
			...fields,
			{
				key: 'extra', type: 'string', label: 'Extra', value: '', visible_if: [{ field: 'mode', equals: 'advanced' }]
			}
		];
		expect(channelFieldVisible(withCondition[5], { mode: 'simple' }, withCondition)).toBe(false);
		expect(visibleChannelFields(withCondition, { mode: 'advanced' }).map((f) => f.key)).toContain('extra');
	});
});

describe('plugin channel cards', () => {
	const channels: NotificationChannel[] = [
		{ key: 'webpush', label: 'Browser push', core: true, enabled: true, active: true },
		{ key: 'mqtt', label: 'MQTT', core: true, enabled: true, configured: true, active: true },
		{ key: 'ntfy', label: 'ntfy', plugin_id: 'spooler.notify.ntfy', enabled: true, configured: true, active: true, fields },
		{ key: 'telegram', label: 'Telegram', plugin_id: 'spooler.notify.telegram', enabled: false, fields },
		{ key: 'org.example.chat', label: 'Chat', plugin_id: 'org.example.chat', enabled: false, fields }
	];

	it('only renders enabled plugin channel cards and lists disabled ones for the hint', () => {
		expect(enabledPluginChannels(channels).map((c) => c.key)).toEqual(['ntfy']);
		expect(disabledPluginChannels(channels).map((c) => c.key)).toEqual(['telegram', 'org.example.chat']);
	});

	it('counts active configured channels including core', () => {
		expect(configuredChannelCount(channels)).toBe(3);
	});
});

describe('the Settings → Notifications page renders channels generically', () => {
	it('has no hardcoded moved-channel fields and uses the theme/responsive layout', () => {
		const source = readFileSync(resolve(import.meta.dirname, '../../routes/settings/notifications/+page.svelte'), 'utf8');
		expect(source).toContain("from '#lib/spooler/notification-channels.js'");
		expect(source).toContain('enabledPluginChannels(channels)');
		expect(source).toContain('visibleChannelFields(');
		expect(source).not.toContain("prefix: 'ntfy.'");
		expect(source).not.toContain("prefix: 'telegram.'");
		expect(source).not.toContain("'discord.webhook'");
		// Theme tokens (work in light and dark), not absolute colours, and a
		// layout that stays usable at 360 px (max-w-2xl + wrapping rows).
		expect(source).not.toMatch(/\b(bg-white|bg-black|text-black|text-white)\b/);
		expect(source).toContain('max-w-2xl');
		expect(source).toContain('flex-wrap');
	});
});
