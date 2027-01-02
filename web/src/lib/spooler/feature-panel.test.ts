import { afterEach, describe, expect, it } from 'vitest';
import { render } from 'svelte/server';
import FeaturePanel from './FeaturePanel.svelte';
import { live } from './live.svelte';
import type { FeatureInfo } from './api-types';

const feature = (over: Partial<FeatureInfo> = {}): FeatureInfo => ({
	key: 'mqtt_integration',
	name: 'MQTT integration',
	description: 'Publish printer status to your own broker.',
	enabled: true,
	locked: false,
	lock_reason: '',
	missing: false,
	risky: false,
	requires: [],
	...over
});

const show = (keys: string[]) => render(FeaturePanel, { props: { keys } }).body;

afterEach(() => {
	live.perms = [];
	live.features = {};
});

describe('the inline feature switch panel', () => {
	it('shows an admin the named switches and their state', () => {
		live.perms = ['settings.manage'];
		live.features = { mqtt_integration: feature() };
		const body = show(['mqtt_integration']);
		expect(body).toContain('MQTT integration');
		expect(body).toContain('Publish printer status to your own broker.');
		expect(body).toContain('aria-label="MQTT integration"');
		expect(body).toMatch(/aria-checked="true"|data-state="checked"/);
		expect(body).toContain('href="https://spooler-v2.github.io/guide/integrations/#mqtt-and-home-assistant"');
		expect(body).toContain('aria-label="Open the guide for MQTT integration"');
		expect(body).toContain('line-clamp-2');
	});

	it('marks risky features and leaves ordinary ones unmarked', () => {
		live.perms = ['settings.manage'];
		live.features = {
			advanced_control: feature({ key: 'advanced_control', name: 'Advanced control', risky: true }),
			backup: feature({ key: 'backup', name: 'Backup' })
		};
		const body = show(['advanced_control', 'backup']);
		expect(body.match(/>Risky</g) ?? []).toHaveLength(1);
		expect(body).toContain('>Risky<');
	});

	it('stays hidden for someone who cannot manage settings', () => {
		live.perms = ['view'];
		live.features = { mqtt_integration: feature() };
		expect(show(['mqtt_integration'])).not.toContain('MQTT integration');
	});

	it('explains why a switch is locked or missing its connection settings', () => {
		live.perms = ['settings.manage'];
		live.features = {
			backup: feature({ key: 'backup', name: 'Backup', enabled: false, locked: true, lock_reason: 'Locked by SPOOLER_FORCE_DISABLE' }),
			notify_mqtt: feature({ key: 'notify_mqtt', name: 'MQTT notifications', missing: true })
		};
		const body = show(['backup', 'notify_mqtt', 'unknown_key']);
		expect(body).toContain('Locked by SPOOLER_FORCE_DISABLE');
		expect(body).toContain('role="status"');
		expect(body).toContain('Needs settings on this page first.');
		expect(body).not.toContain('unknown_key');
	});

	it('asks to switch a feature on when its settings are missing and the fields are hidden', () => {
		live.perms = ['settings.manage'];
		live.features = {
			mqtt_integration: feature({ key: 'mqtt_integration', name: 'MQTT integration', enabled: false, missing: true })
		};
		const body = show(['mqtt_integration']);
		expect(body).toContain('Switch on to enter its settings on this page.');
		expect(body).not.toContain('Needs settings on this page first.');
	});
});
