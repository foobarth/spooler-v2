import { describe, expect, it } from 'vitest';
import { checklist, parseStatus } from './onboarding';

const none = { printer: false, spoolman: false, notifications: false, users: false };

describe('setup checklist (#376)', () => {
	it('lists the printer first and the three optional basics after it', () => {
		const c = checklist({ show: true, steps: none });
		expect(c.items.map((i) => [i.key, i.optional])).toEqual([
			['printer', false],
			['spoolman', true],
			['notifications', true],
			['users', true]
		]);
		expect([c.done, c.total]).toEqual([0, 4]);
	});

	it('counts what the server says is configured', () => {
		const c = checklist({ show: true, steps: { ...none, printer: true, notifications: true } });
		expect(c.items.filter((i) => i.done).map((i) => i.key)).toEqual(['printer', 'notifications']);
		expect(c.done).toBe(2);
		expect(c.allDone).toBe(false);
	});

	it('is all done only when every step is', () => {
		expect(checklist({ show: true, steps: { printer: true, spoolman: true, notifications: true, users: true } }).allDone).toBe(true);
	});

	it('opens the first step that is not done yet', () => {
		expect(checklist({ show: true, steps: { ...none, printer: true } }).firstOpen).toBe('spoolman');
		expect(checklist({ show: true, steps: { printer: true, spoolman: true, notifications: true, users: true } }).firstOpen).toBeNull();
	});
});

describe('parseStatus', () => {
	it('reads the server answer', () => {
		expect(parseStatus({ show: true, steps: { ...none, users: true } })).toEqual({ show: true, steps: { ...none, users: true } });
	});

	it('hides the card on anything it cannot read, rather than guessing', () => {
		expect(parseStatus(null)).toEqual({ show: false, steps: none });
		expect(parseStatus({ show: 'yes' })).toEqual({ show: false, steps: none });
		expect(parseStatus({ show: true, steps: { printer: 1 } }).steps.printer).toBe(false);
	});
});
