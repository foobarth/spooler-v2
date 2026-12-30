import { describe, expect, it } from 'vitest';
import { destinationClearKeys, serializeDestinationValues } from './destination-card';
import type { NotificationChannelField } from './api-types';

const fields = [
	{ key: 'url', type: 'url', label: 'Server', value: 'https://ntfy.sh' },
	{ key: 'topic', type: 'string', label: 'Topic', value: 'alerts' },
	{ key: 'limit', type: 'int', label: 'Limit', min: 1, max: 10, value: 5 },
	{ key: 'ratio', type: 'float', label: 'Ratio', value: 0.5 },
	{ key: 'token', type: 'password', label: 'Token', secret: true, shareable: true, set: true, value: '' },
	{ key: 'enabled', type: 'bool', label: 'Enabled', value: true }
] as NotificationChannelField[];

describe('destination card form serialization', () => {
	it('sends number fields as numbers rather than text', () => {
		const values = serializeDestinationValues(
			fields,
			{ url: 'https://ntfy.sh', topic: 'alerts', limit: '7', ratio: '0.25', token: '', enabled: true },
			false
		);
		expect(values).toEqual({
			url: 'https://ntfy.sh', topic: 'alerts', limit: 7, ratio: 0.25, token: '', enabled: true
		});
	});

	it('omits borrowed shareable fields but keeps them when not borrowing', () => {
		const form = { url: 'https://ntfy.sh', topic: 'alerts', limit: '5', ratio: '0.5', token: 'typed', enabled: true };
		expect(serializeDestinationValues(fields, form, true)).not.toHaveProperty('token');
		expect(serializeDestinationValues(fields, form, false).token).toBe('typed');
	});

	it('sends only fields the user edited', () => {
		const form = { url: 'https://old.example', topic: 'new-topic', limit: '9', ratio: '0.5', token: '', enabled: true };
		const values = serializeDestinationValues(fields, form, false, { topic: true, limit: true });
		expect(values).toEqual({ topic: 'new-topic', limit: 9 });
	});

	it('keeps a typed shareable field out of the request while borrowing', () => {
		const form = { url: 'https://ntfy.sh', topic: 'alerts', limit: '5', ratio: '0.5', token: 'typed-token', enabled: true };
		expect(serializeDestinationValues(fields, form, true, { topic: true, token: true })).toEqual({ topic: 'alerts' });
	});

	it('only filters shareable clears while borrowing', () => {
		expect(destinationClearKeys(fields, ['token'], false)).toEqual(['token']);
		expect(destinationClearKeys(fields, ['token', 'url'], true)).toEqual(['url']);
	});
});
