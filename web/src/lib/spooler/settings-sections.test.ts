import { describe, expect, it } from 'vitest';
import { isSettingsPathActive, settingsGroupsFor } from './settings-sections';

const admin = ['settings.manage', 'users.manage', 'apitokens.manage', 'backup.manage', 'maintenance', 'plugins.install'];
const allFeatures = () => true;
const familyFeatures = (key: string) => key === 'notifications' || key === 'webhook_buttons';

describe('settingsGroupsFor', () => {
	it('keeps the agreed group order and labels', () => {
		const groups = settingsGroupsFor(admin, allFeatures);
		expect(groups.map((g) => g.title)).toEqual(['Personal', 'Printers', 'Integrations', 'Access', 'System']);
		expect(groups.find((g) => g.title === 'Personal')?.items.map((i) => i.label)).toEqual(['Account', 'Appearance', 'Notifications']);
		expect(groups.find((g) => g.title === 'Printers')?.items.map((i) => i.label)).toEqual(['Printers', 'Buttons']);
		expect(groups.find((g) => g.title === 'Integrations')?.items.map((i) => i.label)).toEqual(['MQTT', 'Spoolman', 'Slicer & print requests', 'Camera & monitoring', 'Shared destinations']);
		expect(groups.find((g) => g.title === 'System')?.items.map((i) => i.label)).toEqual(['Plugins', 'Optional modules', 'Backup', 'Storage', 'Forensics & diagnostics', 'Server']);
	});

	it('hides admin sections from a family user', () => {
		const groups = settingsGroupsFor(['view', 'print.request'], familyFeatures);
		expect(groups.map((g) => g.title)).toEqual(['Personal', 'Printers', 'Integrations', 'Access', 'System']);
		expect(groups.find((g) => g.title === 'Personal')?.items.map((i) => i.label)).toEqual(['Account', 'Appearance', 'Notifications']);
		expect(groups.find((g) => g.title === 'Printers')?.items.map((i) => i.label)).toEqual(['Printers']);
		expect(groups.find((g) => g.title === 'Integrations')?.items).toEqual([]);
		expect(groups.find((g) => g.title === 'Access')?.items.map((i) => i.label)).toEqual(['API access']);
		expect(groups.find((g) => g.title === 'System')?.items).toEqual([]);
	});

	it('keeps feature-gated pages reachable for an admin to switch them back on', () => {
		const groups = settingsGroupsFor(admin, (key) => key === 'backup');
		const labels = groups.flatMap((g) => g.items.map((i) => i.label));
		expect(labels).toContain('Backup');
		expect(labels).toContain('Notifications');
		expect(labels).toContain('Buttons');
	});

	it('hides disabled feature pages from a non-admin', () => {
		const groups = settingsGroupsFor(['view'], () => false);
		const labels = groups.flatMap((g) => g.items.map((i) => i.label));
		expect(labels).not.toContain('Notifications');
	});

	it('shows Plugins for plugins.install and API access for everyone', () => {
		const withInstall = settingsGroupsFor(['view', 'plugins.install'], () => true);
		const installLabels = withInstall.flatMap((g) => g.items.map((i) => i.label));
		expect(installLabels).toContain('Plugins');
		expect(installLabels).toContain('API access');
		const withSettings = settingsGroupsFor(['view', 'settings.manage'], () => true);
		const settingsLabels = withSettings.flatMap((g) => g.items.map((i) => i.label));
		expect(settingsLabels).not.toContain('Plugins');
		const viewerLabels = settingsGroupsFor(['view'], () => true).flatMap((g) => g.items.map((i) => i.label));
		expect(viewerLabels).toContain('API access');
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
