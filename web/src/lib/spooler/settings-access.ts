// The permission and feature each settings page's own API demands (httpd/ answers 403 without them).
// The sidebar, the overview list and the page guard all read the section definition, so they cannot disagree.
import { SETTINGS_ITEMS, isSettingsPathActive } from './settings-sections';

function itemFor(pathname: string) {
	return SETTINGS_ITEMS.find((item) => isSettingsPathActive(pathname, item.path));
}

export function settingsNeeds(pathname: string): string | null {
	return itemFor(pathname)?.permission ?? null;
}

export function settingsFeature(pathname: string): string | null {
	return itemFor(pathname)?.feature ?? null;
}

export type SettingsBlock = 'permission' | 'feature' | null;

export function settingsBlock(pathname: string, perms: string[], featureOn?: (key: string) => boolean): SettingsBlock {
	const need = settingsNeeds(pathname);
	if (need !== null && !perms.includes(need)) return 'permission';
	const feature = settingsFeature(pathname);
	if (feature !== null && featureOn && !featureOn(feature)) return 'feature';
	return null;
}

export function canOpenSettings(pathname: string, perms: string[], featureOn?: (key: string) => boolean): boolean {
	return settingsBlock(pathname, perms, featureOn) === null;
}
