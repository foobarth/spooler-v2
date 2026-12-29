import { describe, expect, it } from 'vitest';
import { isSettingsPathActive, settingsGroupsFor } from './settings-sections';

const admin = ['settings.manage', 'users.manage', 'apitokens.manage', 'backup.manage', 'maintenance'];
const allFeatures = () => true;
const familyFeatures = (key: string) => key === 'notifications' || key === 'webhook_buttons';

describe('settingsGroupsFor', () => {
	it('keeps the agreed group order and labels', () => {
		const groups = settingsGroupsFor(admin, allFeatures);
		expect(groups.map((g) => g.title)).toEqual(['Personal', 'Printers', 'Integrations', 'Access', 'System']);
		expect(groups.find((g) => g.title === 'Personal')?.items.map((i) => i.label)).toEqual(['Account', 'Appearance', 'Notifications']);
		expect(groups.find((g) => g.title === 'Printers')?.items.map((i) => i.label)).toEqual(['Printers', 'Buttons']);
	});

	it('hides admin sections and feature-gated pages from a family user', () => {
		const groups = settingsGroupsFor(['view', 'print.request'], familyFeatures);
		expect(groups.map((g) => g.title)).toEqual(['Personal', 'Printers', 'Integrations', 'Access', 'System']);
		expect(groups.find((g) => g.title === 'Personal')?.items.map((i) => i.label)).toEqual(['Account', 'Appearance', 'Notifications']);
		expect(groups.find((g) => g.title === 'Printers')?.items.map((i) => i.label)).toEqual(['Printers']);
		expect(groups.find((g) => g.title === 'Integrations')?.items).toEqual([]);
		expect(groups.find((g) => g.title === 'Access')?.items).toEqual([]);
		expect(groups.find((g) => g.title === 'System')?.items.map((i) => i.label)).toEqual(['Features']);
	});

	it('hides disabled features from an admin', () => {
		const groups = settingsGroupsFor(admin, (key) => key === 'backup');
		const labels = groups.flatMap((g) => g.items.map((i) => i.label));
		expect(labels).toContain('Backup');
		expect(labels).not.toContain('Notifications');
		expect(labels).not.toContain('Buttons');
	});
});

describe('isSettingsPathActive', () => {
	it('matches the page itself and its subpaths, not a shared prefix', () => {
		expect(isSettingsPathActive('/settings/users', '/settings/users')).toBe(true);
		expect(isSettingsPathActive('/settings/users/', '/settings/users')).toBe(true);
		expect(isSettingsPathActive('/settings/users/emma', '/settings/users')).toBe(true);
		expect(isSettingsPathActive('/settings/usersx', '/settings/users')).toBe(false);
		expect(isSettingsPathActive('/settings', '/settings/users')).toBe(false);
	});
});
