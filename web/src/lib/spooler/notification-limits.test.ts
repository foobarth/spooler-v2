import { describe, expect, it } from 'vitest';
import { notificationLimits, notificationLimitValues } from './notification-limits';

describe('notification admin limits', () => {
	it('reads both limits from the integration fields', () => {
		expect(notificationLimits([
			{ key: 'notify.plugin_per_hour', value: 60 },
			{ key: 'notify.allow_local_urls', value: false }
		])).toEqual({ ceiling: '60', allowLocal: false });
		expect(notificationLimits([])).toEqual({ ceiling: '', allowLocal: null });
	});

	it('sends only the limits that were loaded', () => {
		expect(notificationLimitValues('60', false)).toEqual({
			'notify.plugin_per_hour': 60,
			'notify.allow_local_urls': false
		});
		expect(notificationLimitValues('', null)).toEqual({});
		expect(notificationLimitValues('', true)).toEqual({ 'notify.allow_local_urls': true });
	});
});
