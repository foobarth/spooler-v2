import { describe, expect, it } from 'vitest';
import {
	DATASET_GROUP,
	MQTT_GROUP,
	OBICO_GROUP,
	QUIET_HOURS_GROUP,
	SLICER_GROUP,
	SPOOLMAN_GROUP
} from './integration-groups';
import {
	configVisible,
	featureOff,
	groupConfigured,
	groupGateOff,
	showConfiguredSummary,
	splitAdvanced,
	visibleGroupFields
} from './integration-settings';
import type { IntegrationField as Field } from './api-types';

const field = (over: Partial<Field> & Pick<Field, 'key' | 'type' | 'source'>): Field => ({
	label: over.key,
	locked: false,
	value: null,
	...over
});

describe('integration settings disclosure', () => {
	it('considers a group configured when a value comes from the environment, the UI or a saved secret', () => {
		const fields = [
			field({ key: 'spaghetti.url', type: 'url', source: 'default', value: '' }),
			field({ key: 'spaghetti.token', type: 'secret', source: 'default', set: false })
		];
		expect(groupConfigured(fields, OBICO_GROUP)).toBe(false);
		expect(groupConfigured([field({ key: 'spaghetti.url', type: 'url', source: 'ui', value: 'http://ml:3333' })], OBICO_GROUP)).toBe(true);
		expect(groupConfigured([field({ key: 'spaghetti.url', type: 'url', source: 'env', value: 'http://ml:3333' })], OBICO_GROUP)).toBe(true);
		expect(groupConfigured([field({ key: 'spaghetti.token', type: 'secret', source: 'default', set: true })], OBICO_GROUP)).toBe(true);
		expect(groupConfigured([field({ key: 'mqtt.url', type: 'url', source: 'ui', value: 'mqtt://broker' })], OBICO_GROUP)).toBe(false);
	});

	it('shares the off / gate predicates between rendering and saving', () => {
		expect(featureOff(OBICO_GROUP, true)).toBe(false);
		expect(featureOff(OBICO_GROUP, false)).toBe(true);
		expect(featureOff(SLICER_GROUP, false)).toBe(false);
		expect(groupGateOff(QUIET_HOURS_GROUP, { 'quiet_hours.enabled': false })).toBe(true);
		expect(groupGateOff(QUIET_HOURS_GROUP, { 'quiet_hours.enabled': true })).toBe(false);
		expect(groupGateOff(OBICO_GROUP, {})).toBe(false);
	});

	it('hides an off feature setup, and offers a summary to review configured values', () => {
		expect(configVisible(OBICO_GROUP, false, false)).toBe(false);
		expect(configVisible(OBICO_GROUP, true, false)).toBe(true);
		expect(configVisible(OBICO_GROUP, false, true)).toBe(true);
		expect(configVisible(SLICER_GROUP, false, false)).toBe(true);
		expect(showConfiguredSummary(OBICO_GROUP, false, false)).toBe(false);
		expect(showConfiguredSummary(OBICO_GROUP, false, true)).toBe(true);
		expect(showConfiguredSummary(OBICO_GROUP, true, true)).toBe(false);
	});

	it('quiet hours shows only its switch until the window is on, without hiding the switch to save', () => {
		const fields = [
			field({ key: 'quiet_hours.enabled', type: 'bool', source: 'default', value: false }),
			field({ key: 'quiet_hours.queue', type: 'bool', source: 'default', value: false }),
			field({ key: 'quiet_hours.start', type: 'text', source: 'default', value: '22:00' })
		];
		expect(visibleGroupFields(fields, QUIET_HOURS_GROUP, { 'quiet_hours.enabled': false }).map((f) => f.key)).toEqual(['quiet_hours.enabled']);
		expect(visibleGroupFields(fields, QUIET_HOURS_GROUP, { 'quiet_hours.enabled': true }).map((f) => f.key)).toEqual(['quiet_hours.enabled', 'quiet_hours.queue', 'quiet_hours.start']);
		// A gated feature group shows all its fields once it is on or being reviewed.
		expect(visibleGroupFields([field({ key: 'spaghetti.url', type: 'url', source: 'default', value: '' })], OBICO_GROUP, {}).map((f) => f.key)).toEqual(['spaghetti.url']);
	});

	it('keeps secondary fields behind the local Show advanced disclosure', () => {
		const fields = [
			field({ key: 'spaghetti.url', type: 'url', source: 'default', value: '' }),
			field({ key: 'spaghetti.threshold', type: 'int', source: 'default', value: 50 }),
			field({ key: 'spaghetti.frames', type: 'int', source: 'default', value: 3 }),
			field({ key: 'spaghetti.interval_s', type: 'int', source: 'default', value: 60 })
		];
		const { basic, advanced } = splitAdvanced(fields, OBICO_GROUP);
		expect(basic.map((f) => f.key)).toEqual(['spaghetti.url']);
		expect(advanced.map((f) => f.key)).toEqual(['spaghetti.threshold', 'spaghetti.frames', 'spaghetti.interval_s']);
		expect(splitAdvanced([field({ key: 'slicer.url', type: 'url', source: 'default', value: '' })], SLICER_GROUP)).toEqual({
			basic: [],
			advanced: [expect.objectContaining({ key: 'slicer.url' })]
		});
		expect(splitAdvanced([field({ key: 'quiet_hours.start', type: 'text', source: 'default', value: '22:00' })], QUIET_HOURS_GROUP)).toEqual({
			basic: [expect.objectContaining({ key: 'quiet_hours.start' })],
			advanced: []
		});
	});
});
