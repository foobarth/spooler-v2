// A device found by one of the driver plugins' network scans. The server
// validates the list and adds the driver type; the dialog only confirms it.
export type DiscoveredPrinter = {
	type: string;
	ip: string;
	name: string;
	id: string | null;
};

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);

/** Read the generic discovery response, dropping malformed and duplicate entries. */
export function parseDiscovered(raw: unknown): DiscoveredPrinter[] {
	if (!Array.isArray(raw)) return [];
	const out: DiscoveredPrinter[] = [];
	const seen = new Set<string>();
	for (const item of raw) {
		if (!isRecord(item)) continue;
		const type = typeof item.type === 'string' ? item.type.trim() : '';
		const ip = typeof item.ip === 'string' ? item.ip.trim() : '';
		if (!type || !ip || seen.has(ip)) continue;
		const name = typeof item.name === 'string' && item.name.trim() ? item.name.trim() : ip;
		const id = typeof item.id === 'string' && item.id.trim() ? item.id.trim() : null;
		out.push({ type, ip, name, id });
		seen.add(ip);
	}
	return out;
}

/** Only prefill the first hit while the dialog's fields are still untouched. */
export function autoPick(found: DiscoveredPrinter[], picked: string, touched: boolean): DiscoveredPrinter | null {
	if (touched || picked || !found.length) return null;
	return found[0] ?? null;
}
