// Formatting helpers for Settings -> Storage (read-only inventory).
import type { PrinterStorage } from './models.js';

export function formatBytes(value: number | null | undefined): string {
	if (value == null || !Number.isFinite(value)) return '—';
	let amount = Math.max(0, value);
	const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'];
	let index = 0;
	while (amount >= 1024 && index < units.length - 1) {
		amount /= 1024;
		index += 1;
	}
	if (index === 0) return `${Math.round(amount)} B`;
	return `${amount.toFixed(1)} ${units[index]}`;
}

export function formatWhen(epoch: number | null | undefined): string {
	if (epoch == null || !Number.isFinite(epoch)) return '—';
	const date = new Date(epoch * 1000);
	if (Number.isNaN(date.getTime())) return '—';
	return date.toLocaleString();
}

/** Whether a printer actually reported any storage figures. */
export function hasReportedStorage(storage: PrinterStorage): boolean {
	if (!storage.supported) return false;
	return storage.total_bytes !== null || storage.used_bytes !== null
		|| storage.free_bytes !== null || storage.file_count !== null;
}
