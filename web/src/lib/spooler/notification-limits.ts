// Admin notification limits read from /api/integrations and written back in one PATCH.
export type IntegrationField = { key: string; value?: unknown };

export function notificationLimits(fields: readonly IntegrationField[]): { ceiling: string; allowLocal: boolean | null } {
	const ceiling = fields.find((f) => f.key === 'notify.plugin_per_hour');
	const local = fields.find((f) => f.key === 'notify.allow_local_urls');
	return {
		ceiling: ceiling ? String(ceiling.value ?? '') : '',
		allowLocal: local ? local.value !== false : null
	};
}

export function notificationLimitValues(ceiling: string | number, allowLocal: boolean | null): Record<string, unknown> {
	const values: Record<string, unknown> = {};
	if (ceiling !== '') values['notify.plugin_per_hour'] = Number(ceiling);
	if (allowLocal !== null) values['notify.allow_local_urls'] = allowLocal;
	return values;
}
