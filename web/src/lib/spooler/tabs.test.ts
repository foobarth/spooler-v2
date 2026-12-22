import { describe, expect, it } from 'vitest';
import { splitTabs } from './tabs';

const item = (label: string, tab = false, count?: number, active = false) => ({ label, tab, count, active });
const labels = (xs: { label: string }[]) => xs.map((x) => x.label);

describe('the tab bar on a phone', () => {
	it('shows the four main pages and leaves the rest to More', () => {
		const { tabs, more } = splitTabs([item('Printers', true), item('Queue', true), item('Requests', true), item('Spools', true), item('Stats'), item('Service'), item('Settings')]);
		expect(labels(tabs)).toEqual(['Printers', 'Queue', 'Requests', 'Spools']);
		expect(labels(more.items)).toEqual(['Stats', 'Service', 'Settings']);
	});
	it('fills a place left empty by a feature that is off', () => {
		const { tabs } = splitTabs([item('Printers', true), item('Queue', true), item('Requests', true), item('Stats'), item('Service'), item('Settings')]);
		expect(labels(tabs)).toEqual(['Printers', 'Queue', 'Requests', 'Stats']);
	});
	it('carries the counts and the active page of what More holds', () => {
		const four = ['a', 'b', 'c', 'd'].map((l) => item(l, true));
		expect(splitTabs([...four, item('Service', false, 2), item('Settings')]).more).toMatchObject({ count: 2, active: false });
		expect(splitTabs([...four, item('Settings', false, undefined, true)]).more).toMatchObject({ count: 0, active: true });
	});
});
