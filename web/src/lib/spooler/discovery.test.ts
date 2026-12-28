import { describe, expect, it } from 'vitest';
import { autoPick, parseDiscovered } from './discovery';

describe('network discovery results', () => {
	it('keeps valid devices, fills a missing name and drops malformed or duplicate entries', () => {
		expect(parseDiscovered([
			{ type: 'cc1', ip: '192.0.2.5', name: 'Workshop', id: 'MB5' },
			{ type: 'cc2', ip: '192.0.2.6' },
			{ type: 'cc1', ip: '192.0.2.5', name: 'Duplicate' },
			{ type: '', ip: '192.0.2.7', name: 'No type' },
			{ type: 'cc1', ip: ' ', name: 'No IP' },
			'bad'
		])).toEqual([
			{ type: 'cc1', ip: '192.0.2.5', name: 'Workshop', id: 'MB5' },
			{ type: 'cc2', ip: '192.0.2.6', name: '192.0.2.6', id: null }
		]);
	});

	it('returns an empty list for a malformed response', () => {
		expect(parseDiscovered({ printers: [] })).toEqual([]);
		expect(parseDiscovered(null)).toEqual([]);
	});

	it('picks the first result only while the form is untouched', () => {
		const first = { type: 'cc1', ip: '192.0.2.5', name: 'Workshop', id: null };
		expect(autoPick([first], '', false)).toEqual(first);
		expect(autoPick([first], '', true)).toBeNull();
		expect(autoPick([first], 'cc1|192.0.2.5', false)).toBeNull();
		expect(autoPick([], '', false)).toBeNull();
	});
});
