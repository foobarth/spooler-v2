// Progressive-disclosure rules for integration config groups: a feature's
// fields stay hidden until it is on, configured values remain reviewable, and
// secondary fields sit behind a local Show advanced disclosure.
import type { IntegrationGroup } from './integration-groups';
import type { IntegrationField as Field } from './api-types';

export type FieldDraft = Record<string, string | number | boolean>;

function groupFields(fields: Field[], g: IntegrationGroup): Field[] {
	return fields.filter((f) => f.key.startsWith(g.prefix));
}

export function groupConfigured(fields: Field[], g: IntegrationGroup): boolean {
	return groupFields(fields, g).some((f) => f.source === 'ui' || f.source === 'env' || f.set === true);
}

export function featureOff(g: IntegrationGroup, featureOn: boolean): boolean {
	return !!g.feature && !featureOn;
}

export function groupGateOff(g: IntegrationGroup, draft: FieldDraft): boolean {
	return !!g.enabledField && !draft[g.enabledField];
}

export function configVisible(g: IntegrationGroup, featureOn: boolean, reviewing: boolean): boolean {
	return !g.feature || featureOn || reviewing;
}

export function showConfiguredSummary(g: IntegrationGroup, featureOn: boolean, configured: boolean): boolean {
	return featureOff(g, featureOn) && configured;
}

/** Hidden fields (feature off, or the group's own switch off) are left out of Save. */
export function visibleGroupFields(fields: Field[], g: IntegrationGroup, draft: FieldDraft): Field[] {
	const gf = groupFields(fields, g);
	if (!groupGateOff(g, draft)) return gf;
	return gf.filter((f) => f.key === g.enabledField);
}

export function splitAdvanced(fields: Field[], g: IntegrationGroup): { basic: Field[]; advanced: Field[] } {
	const adv = new Set(g.advanced ?? []);
	return { basic: fields.filter((f) => !adv.has(f.key)), advanced: fields.filter((f) => adv.has(f.key)) };
}
