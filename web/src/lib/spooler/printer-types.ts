// The registered printer types (built-ins and plugin drivers) from
// GET /api/printer-types. Settings → Printers gets labels, access-code fields
// and capabilities from here instead of hardcoding one entry per driver.

import type { PrinterTypeInfo } from './api-types';
export type { PrinterTypeInfo } from './api-types';

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);
const strings = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : []);

/** Read the type-list response, dropping malformed entries. */
export function parsePrinterTypes(raw: unknown): PrinterTypeInfo[] {
	if (!Array.isArray(raw)) return [];
	const out: PrinterTypeInfo[] = [];
	for (const item of raw) {
		if (!isRecord(item) || typeof item.type !== 'string' || !item.type) continue;
		out.push({
			type: item.type,
			name: typeof item.name === 'string' && item.name ? item.name : item.type,
			capabilities: strings(item.capabilities),
			access_code_label: typeof item.access_code_label === 'string' ? item.access_code_label : null,
			access_code_required: item.access_code_required === true,
			access_code_hint: typeof item.access_code_hint === 'string' ? item.access_code_hint : null,
			builtin: item.builtin === true,
			plugin: typeof item.plugin === 'string' ? item.plugin : null,
			model_hints: strings(item.model_hints),
			manufacturer: typeof item.manufacturer === 'string' ? item.manufacturer : null,
			model: typeof item.model === 'string' ? item.model : null,
			enabled: item.enabled !== false,
			source: typeof item.source === 'string' ? item.source : null,
			experimental: item.experimental === true
		});
	}
	return out;
}

const findType = (types: PrinterTypeInfo[], type: string): PrinterTypeInfo | undefined => types.find((t) => t.type === type);

export function typeLabel(types: PrinterTypeInfo[], type: string): string {
	return findType(types, type)?.name ?? type.toUpperCase();
}

export function typeExperimental(types: PrinterTypeInfo[], type: string): boolean {
	return findType(types, type)?.experimental === true;
}

export function typeNeedsAccessCode(types: PrinterTypeInfo[], type: string): boolean {
	return findType(types, type)?.access_code_required ?? false;
}

export function typeShowsAccessCode(types: PrinterTypeInfo[], type: string): boolean {
	const info = findType(types, type);
	return !!info && (info.access_code_required || !!info.access_code_label);
}

export function accessCodeLabel(types: PrinterTypeInfo[], type: string): string {
	return findType(types, type)?.access_code_label ?? 'Access code';
}

export function accessCodeHint(types: PrinterTypeInfo[], type: string): string {
	const info = findType(types, type);
	return info?.access_code_hint ?? info?.access_code_label ?? '';
}

export function typeHasCapability(types: PrinterTypeInfo[], type: string, capability: string): boolean {
	return findType(types, type)?.capabilities.includes(capability) ?? false;
}

/** False for a catalog driver plugin that is not enabled yet (Add printer
 *  enables it when the printer is added); true for active types. */
export function typeEnabled(types: PrinterTypeInfo[], type: string): boolean {
	return findType(types, type)?.enabled !== false;
}
