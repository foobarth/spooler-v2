import { describe, expect, it } from 'vitest';
import { canOpenSettings, settingsBlock, settingsNeeds } from './settings-access';

describe('settingsNeeds', () => {
	it('names the permission the page\'s own API demands', () => {
		expect(settingsNeeds('/settings/users')).toBe('users.manage');
		expect(settingsNeeds('/settings/api')).toBeNull();
		expect(settingsNeeds('/settings/plugins')).toBe('plugins.install');
		expect(settingsNeeds('/settings/backup')).toBe('backup.manage');
		expect(settingsNeeds('/settings/mqtt')).toBe('settings.manage');
		expect(settingsNeeds('/settings/spoolman')).toBe('settings.manage');
		expect(settingsNeeds('/settings/slicer')).toBe('settings.manage');
		expect(settingsNeeds('/settings/camera')).toBe('settings.manage');
		expect(settingsNeeds('/settings/shared-destinations')).toBe('settings.manage');
		expect(settingsNeeds('/settings/features')).toBe('settings.manage');
		expect(settingsNeeds('/settings/server')).toBe('settings.manage');
		expect(settingsNeeds('/settings/buttons')).toBe('settings.manage');
		expect(settingsNeeds('/settings/forensics')).toBe('maintenance');
		expect(settingsNeeds('/settings/storage')).toBe('maintenance');
	});

	it('also matches below the page and with a trailing slash', () => {
		expect(settingsNeeds('/settings/users/')).toBe('users.manage');
		expect(settingsNeeds('/settings/users/emma')).toBe('users.manage');
	});

	it('needs nothing for the overview, the password page and pages for everyone', () => {
		expect(settingsNeeds('/settings')).toBeNull();
		expect(settingsNeeds('/settings/api')).toBeNull();
		expect(settingsNeeds('/settings/account')).toBeNull();
		expect(settingsNeeds('/settings/appearance')).toBeNull();
		expect(settingsNeeds('/settings/password')).toBeNull();
		expect(settingsNeeds('/settings/printers')).toBeNull();
		expect(settingsNeeds('/settings/usersx')).toBeNull();
	});
});

describe('canOpenSettings', () => {
	it('is true when the permission is held or the page needs none', () => {
		expect(canOpenSettings('/settings/users', ['users.manage'])).toBe(true);
		expect(canOpenSettings('/settings/password', [])).toBe(true);
		expect(canOpenSettings('/settings/api', [])).toBe(true);
		expect(canOpenSettings('/settings/plugins', ['settings.manage'])).toBe(false);
		expect(canOpenSettings('/settings/plugins', ['plugins.install'])).toBe(true);
	});

	it('is false without the permission', () => {
		expect(canOpenSettings('/settings/users', ['settings.manage'])).toBe(false);
		expect(canOpenSettings('/settings/backup', [])).toBe(false);
	});

	it('also checks a page feature gate when the caller provides one', () => {
		expect(canOpenSettings('/settings/notifications', [], () => false)).toBe(false);
		expect(canOpenSettings('/settings/notifications', [], () => true)).toBe(true);
		expect(canOpenSettings('/settings/buttons', ['settings.manage'], () => false)).toBe(false);
		expect(canOpenSettings('/settings/printers', [], () => false)).toBe(true);
	});

	it('distinguishes a missing permission from a switched-off feature', () => {
		expect(settingsBlock('/settings/users', [], () => true)).toBe('permission');
		expect(settingsBlock('/settings/notifications', [], () => false)).toBe('feature');
		expect(settingsBlock('/settings/buttons', [], () => false)).toBe('permission');
		expect(settingsBlock('/settings/notifications', [], () => true)).toBeNull();
	});
});
