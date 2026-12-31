import { describe, expect, it } from 'vitest';
import { searchSettings } from './settings-search';
import { settingsGroupsFor } from './settings-sections';

const admin = ['settings.manage', 'users.manage', 'apitokens.manage', 'backup.manage', 'maintenance'];
const groups = settingsGroupsFor(admin, () => true);

const paths = (query: string, features: Record<string, { name?: string; description?: string }> = {}) =>
	searchSettings(groups, query, features).map((m) => m.item.path);

describe('settings search', () => {
	it('finds sections by label, keyword and multi-word query', () => {
		expect(paths('backup')[0]).toBe('/settings/backup');
		expect(paths('notify')).toContain('/settings/notifications');
		expect(paths('quiet hours')[0]).toBe('/settings/slicer');
		expect(paths('quiet')[0]).toBe('/settings/slicer');
		expect(paths('obico')).toContain('/settings/camera');
		expect(paths('new version notice')).toContain('/settings/server');
		expect(paths('dark mode')).toContain('/settings/appearance');
		expect(paths('timezone')).toContain('/settings/slicer');
		expect(paths('time zone')).toContain('/settings/slicer');
		expect(paths('delete')).toContain('/settings/api');
		expect(paths('users and roles')).toContain('/settings/users');
		expect(paths('zzzz')).toEqual([]);
		expect(paths('   ')).toEqual([]);
	});

	it('searches live feature names and descriptions for the pages that own them', () => {
		const features = {
			spaghetti_detection: { name: 'Spaghetti detection', description: 'Watch running prints with a self-hosted Obico detector.' },
			mqtt_integration: { name: 'MQTT integration', description: 'Publish printer state to a broker.' }
		};
		expect(paths('running prints', features)).toContain('/settings/camera');
		expect(paths('obico', features)).toContain('/settings/camera');
		expect(searchSettings(groups, 'obico', features).find((m) => m.item.path === '/settings/camera')?.context).toContain('Obico');
		expect(paths('printer state', features)).toContain('/settings/mqtt');
		expect(paths('running prints')).not.toContain('/settings/camera');
	});

	it('only searches the groups a person may open and keeps a short context line', () => {
		const family = settingsGroupsFor(['view'], () => true);
		expect(searchSettings(family, 'users').map((m) => m.item.path)).toEqual([]);
		expect(searchSettings(family, 'backup').map((m) => m.item.path)).toEqual([]);
		expect(searchSettings(family, 'notifications').map((m) => m.item.path)).toContain('/settings/notifications');
		const familyFeaturesOff = settingsGroupsFor(['view'], () => false);
		expect(searchSettings(familyFeaturesOff, 'notifications').map((m) => m.item.path)).toEqual([]);
		const [match] = searchSettings(groups, 'mqtt');
		expect(match.group.title).toBe('Integrations');
		expect(match.context.length).toBeGreaterThan(5);
		expect(match.context.length).toBeLessThan(160);
	});

	it('ranks a label match ahead of a description or keyword match', () => {
		const matches = searchSettings(groups, 'backup');
		expect(matches[0].item.label).toBe('Backup');
		const [camera] = searchSettings(groups, 'spaghetti');
		expect(camera.item.label).toBe('Camera & monitoring');
	});
});
