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
	description: string;
	permission?: string;
	feature?: string;
	/** Plain words people use when looking for this page. */
	keywords?: string[];
	/** Feature keys whose names/descriptions Settings search includes for this page. */
	searchFeatures?: string[];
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
	{
		id: 'account', group: 'personal', label: 'Account', path: '/settings/account', icon: KeyRound,
		description: 'Password, security and active sessions.',
		keywords: ['password', 'security', 'sessions', 'login', 'sign out', 'profile']
	},
	{
		id: 'appearance', group: 'personal', label: 'Appearance', path: '/settings/appearance', icon: Sun,
		description: 'Theme, light, dark and display.',
		keywords: ['theme', 'light', 'dark', 'dark mode', 'system', 'colours', 'display']
	},
	{
		id: 'notifications', group: 'personal', label: 'Notifications', path: '/settings/notifications', icon: Bell,
		description: 'Your destinations and the events you hear about.',
		keywords: ['events', 'alerts', 'notify', 'push', 'ntfy', 'telegram', 'discord', 'mattermost', 'webhook', 'browser push', 'delete'],
		feature: 'notifications',
		searchFeatures: ['notifications', 'notify_webpush', 'notify_mqtt']
	},
	{
		id: 'printers', group: 'printers', label: 'Printers', path: '/settings/printers', icon: Printer,
		description: 'Add, edit and remove printers.',
		keywords: ['add printer', 'ip', 'scan', 'network', 'firmware', 'automatic light', 'advanced control', 'moonraker', 'prusa', 'klipper', 'cc1', 'cc2', 'delete'],
		searchFeatures: ['advanced_control']
	},
	{
		id: 'buttons', group: 'printers', label: 'Buttons', path: '/settings/buttons', icon: Zap,
		description: 'Webhook and power buttons on cards and in the menu.',
		keywords: ['webhook', 'home assistant', 'shelly', 'power', 'plug', 'auto off'],
		permission: 'settings.manage',
		feature: 'webhook_buttons',
		searchFeatures: ['webhook_buttons']
	},
	{
		id: 'mqtt', group: 'integrations', label: 'MQTT', path: '/settings/mqtt', icon: Plug,
		description: 'Broker connection and Home Assistant discovery.',
		keywords: ['broker', 'home assistant', 'discovery', 'mosquitto', 'tls', 'camera snapshots'],
		permission: 'settings.manage',
		searchFeatures: ['mqtt_integration']
	},
	{
		id: 'spoolman', group: 'integrations', label: 'Spoolman', path: '/settings/spoolman', icon: Disc3,
		description: 'Filament inventory, tray linking and deductions.',
		keywords: ['filament', 'spools', 'canvas', 'auto-link', 'deduct', 'inventory', 'catalogue', 'spoolman'],
		permission: 'settings.manage',
		searchFeatures: ['spoolman', 'canvas_autolink']
	},
	{
		id: 'slicer', group: 'integrations', label: 'Slicer & print requests', path: '/settings/slicer', icon: ListOrdered,
		description: 'Queue, slicer upload, print requests and quiet hours.',
		keywords: ['queue', 'job queue', 'octoprint', 'octoslicer', 'orcaslicer', 'prusaslicer', 'print requests', 'quiet hours', 'scheduler', 'time zone', 'timezone'],
		permission: 'settings.manage',
		searchFeatures: ['job_queue', 'slicer_upload', 'print_requests']
	},
	{
		id: 'camera', group: 'integrations', label: 'Camera & monitoring', path: '/settings/camera', icon: Camera,
		description: 'Camera, print pictures, spaghetti detection and picture collection.',
		keywords: ['snapshot', 'obico', 'spaghetti', 'failure detection', 'dataset', 'pictures', 'monitoring'],
		permission: 'settings.manage',
		searchFeatures: ['camera', 'print_snapshot', 'spaghetti_detection', 'dataset_collection']
	},
	{
		id: 'shared-destinations', group: 'integrations', label: 'Shared destinations', path: '/settings/shared-destinations', icon: Send,
		description: 'Shared destinations and shared events for group alerts.',
		keywords: ['group chat', 'shared events', 'webhook', 'telegram', 'ntfy', 'mqtt', 'destinations'],
		permission: 'settings.manage',
		searchFeatures: ['notifications']
	},
	{
		id: 'users', group: 'access', label: 'Users and roles', path: '/settings/users', icon: Users,
		description: 'People, roles and permissions.',
		keywords: ['roles', 'permissions', 'family', 'admin', 'login', 'accounts'],
		permission: 'users.manage'
	},
	{
		id: 'api', group: 'access', label: 'API access', path: '/settings/api', icon: Code,
		description: 'API keys for other programs, slicers and request pages.',
		keywords: ['keys', 'token', 'external api', 'octoprint', 'moonraker', 'camera', 'home assistant', 'requests', 'delete'],
		permission: 'apitokens.manage',
		searchFeatures: ['external_api']
	},
	{
		id: 'plugins', group: 'system', label: 'Plugins', path: '/settings/plugins', icon: Puzzle,
		description: 'Transports, printer drivers and installed plugins.',
		keywords: ['telegram', 'discord', 'ntfy', 'webhook', 'mattermost', 'matrix', 'printer drivers', 'transports', 'install plugin', 'delete'],
		permission: 'settings.manage'
	},
	{
		id: 'features', group: 'system', label: 'Optional modules', path: '/settings/features', icon: ToggleLeft,
		description: 'Statistics and the service logbook.',
		keywords: ['statistics', 'stats', 'history', 'service logbook', 'maintenance', 'optional'],
		permission: 'settings.manage',
		searchFeatures: ['statistics', 'service_log']
	},
	{
		id: 'backup', group: 'system', label: 'Backup', path: '/settings/backup', icon: Archive,
		description: 'Manual and automatic backups, and restore.',
		keywords: ['backup', 'restore', 'download', 'zip', 'automatic backups'],
		permission: 'backup.manage',
		feature: 'backup',
		searchFeatures: ['backup']
	},
	{
		id: 'storage', group: 'system', label: 'Storage', path: '/settings/storage', icon: HardDrive,
		description: 'Disk use and cleanup.',
		keywords: ['disk', 'space', 'files', 'cleanup', 'garbage', 'previews', 'uploads'],
		permission: 'maintenance'
	},
	{
		id: 'forensics', group: 'system', label: 'Forensics & diagnostics', path: '/settings/forensics', icon: FileSearch,
		description: 'Diagnostics, raw captures and recording.',
		keywords: ['diagnostics', 'logs', 'capture', 'raw', 'debug', 'bundle', 'report', 'delete'],
		permission: 'maintenance'
	},
	{
		id: 'server', group: 'system', label: 'Server', path: '/settings/server', icon: Server,
		description: 'Environment, update notice and setup helper.',
		keywords: ['env', 'environment', '.env', 'ports', 'version', 'update', 'new version notice', 'setup guide', 'onboarding'],
		permission: 'settings.manage',
		searchFeatures: ['update_check']
	}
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
