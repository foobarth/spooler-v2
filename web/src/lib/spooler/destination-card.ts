// Destination card form helpers: typed field values and explicit borrowing rules.
import type { NotificationChannelField } from './api-types';

export type DestinationFormValue = string | boolean;

export function initialDestinationForm(
	fields: NotificationChannelField[]
): Record<string, DestinationFormValue> {
	const out: Record<string, DestinationFormValue> = {};
	for (const f of fields) out[f.key] = f.type === 'bool' ? !!f.value : f.secret ? '' : String(f.value ?? '');
	return out;
}

/** The PATCH values for a destination card; borrowed shareable and untouched fields are never sent. */
export function serializeDestinationValues(
	fields: NotificationChannelField[],
	form: Record<string, DestinationFormValue>,
	borrowing: boolean,
	edited?: Record<string, true>
): Record<string, unknown> {
	const values: Record<string, unknown> = {};
	for (const f of fields) {
		if (edited && !edited[f.key]) continue;
		if (borrowing && f.shareable) continue;
		const raw = form[f.key];
		if (f.type === 'bool') {
			values[f.key] = !!raw;
		} else if (f.type === 'int' || f.type === 'float') {
			const text = String(raw ?? '').trim();
			if (text === '') {
				values[f.key] = '';
			} else {
				const n = Number(text);
				values[f.key] = Number.isFinite(n) ? n : raw;
			}
		} else {
			values[f.key] = raw ?? '';
		}
	}
	return values;
}

/** Clear keys are only dropped for shareable fields while that field is borrowed. */
export function destinationClearKeys(
	fields: NotificationChannelField[],
	clears: string[],
	borrowing: boolean
): string[] {
	if (!borrowing) return [...clears];
	const shareable = new Set(fields.filter((f) => f.shareable).map((f) => f.key));
	return clears.filter((key) => !shareable.has(key));
}
