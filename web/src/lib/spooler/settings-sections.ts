// The one definition of the Settings sections: used by the desktop sidebar,
// the phone/tablet list, and the page-access guard.
import { Archive, Bell, Camera, Code, Disc3, FileSearch, HardDrive, KeyRound, ListOrdered, Plug, Printer, Puzzle, Send, Server, Sun, ToggleLeft, Users, Zap } from '@lucide/svelte';

export type SettingsGroupId = 'personal' | 'printers' | 'integrations' | 'access' | 'system';

export type SettingsPath =
	| '/settings/account'
	| '/settings/appearance'
	| '/settings/notifications'
	| '/settings/printers'
	| '/settings/buttons'
	| '/settings/mqtt'
	| '/settings/spoolman'
	| '/settings/slicer'
	| '/settings/camera'
	| '/settings/shared-destinations'
	| '/settings/users'
	| '/settings/api'
	| '/settings/plugins'
	| '/settings/features'
	| '/settings/backup'
	| '/settings/storage'
	| '/settings/forensics'
	| '/settings/server';

export type SettingsItem = {
	id: string;
	group: SettingsGroupId;
	label: string;
	path: SettingsPath;
	icon: typeof Bell;
	permission?: string;
	feature?: string;
};

export type SettingsGroup = { id: SettingsGroupId; title: string; items: SettingsItem[] };

export const SETTINGS_GROUPS: { id: SettingsGroupId; title: string }[] = [
	{ id: 'personal', title: 'Personal' },
	{ id: 'printers', title: 'Printers' },
	{ id: 'integrations', title: 'Integrations' },
	{ id: 'access', title: 'Access' },
	{ id: 'system', title: 'System' }
];

export const SETTINGS_ITEMS: SettingsItem[] = [
	{ id: 'account', group: 'personal', label: 'Account', path: '/settings/account', icon: KeyRound },
	{ id: 'appearance', group: 'personal', label: 'Appearance', path: '/settings/appearance', icon: Sun },
	{ id: 'notifications', group: 'personal', label: 'Notifications', path: '/settings/notifications', icon: Bell, feature: 'notifications' },
	{ id: 'printers', group: 'printers', label: 'Printers', path: '/settings/printers', icon: Printer },
	{ id: 'buttons', group: 'printers', label: 'Buttons', path: '/settings/buttons', icon: Zap, permission: 'settings.manage', feature: 'webhook_buttons' },
	{ id: 'mqtt', group: 'integrations', label: 'MQTT', path: '/settings/mqtt', icon: Plug, permission: 'settings.manage' },
	{ id: 'spoolman', group: 'integrations', label: 'Spoolman', path: '/settings/spoolman', icon: Disc3, permission: 'settings.manage' },
	{ id: 'slicer', group: 'integrations', label: 'Slicer & print requests', path: '/settings/slicer', icon: ListOrdered, permission: 'settings.manage' },
	{ id: 'camera', group: 'integrations', label: 'Camera & monitoring', path: '/settings/camera', icon: Camera, permission: 'settings.manage' },
	{ id: 'shared-destinations', group: 'integrations', label: 'Shared destinations', path: '/settings/shared-destinations', icon: Send, permission: 'settings.manage' },
	{ id: 'users', group: 'access', label: 'Users and roles', path: '/settings/users', icon: Users, permission: 'users.manage' },
	{ id: 'api', group: 'access', label: 'API access', path: '/settings/api', icon: Code, permission: 'apitokens.manage' },
	{ id: 'plugins', group: 'system', label: 'Plugins', path: '/settings/plugins', icon: Puzzle, permission: 'settings.manage' },
	{ id: 'features', group: 'system', label: 'Optional modules', path: '/settings/features', icon: ToggleLeft, permission: 'settings.manage' },
	{ id: 'backup', group: 'system', label: 'Backup', path: '/settings/backup', icon: Archive, permission: 'backup.manage', feature: 'backup' },
	{ id: 'storage', group: 'system', label: 'Storage', path: '/settings/storage', icon: HardDrive, permission: 'maintenance' },
	{ id: 'forensics', group: 'system', label: 'Forensics & diagnostics', path: '/settings/forensics', icon: FileSearch, permission: 'maintenance' },
	{ id: 'server', group: 'system', label: 'Server', path: '/settings/server', icon: Server, permission: 'settings.manage' }
];

export function settingsGroupsFor(perms: readonly string[], featureOn: (key: string) => boolean): SettingsGroup[] {
	return SETTINGS_GROUPS.map((group) => ({
		...group,
		items: SETTINGS_ITEMS.filter(
			(item) =>
				item.group === group.id &&
				(!item.permission || perms.includes(item.permission)) &&
				(!item.feature || featureOn(item.feature) || perms.includes('settings.manage'))
		)
	}));
}

export function isSettingsPathActive(pathname: string, itemPath: string): boolean {
	const path = pathname.replace(/\/+$/, '') || '/';
	const item = itemPath.replace(/\/+$/, '') || '/';
	return path === item || path.startsWith(item + '/');
}
