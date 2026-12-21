import { describe, expect, it } from 'vitest';
import { formatBytes, formatWhen, hasReportedStorage } from './storage';

describe('formatBytes', () => {
	it('uses binary units with one decimal above bytes', () => {
		expect(formatBytes(null)).toBe('—');
		expect(formatBytes(undefined)).toBe('—');
		expect(formatBytes(0)).toBe('0 B');
		expect(formatBytes(512)).toBe('512 B');
		expect(formatBytes(1024)).toBe('1.0 KiB');
		expect(formatBytes(1536)).toBe('1.5 KiB');
		expect(formatBytes(1024 ** 3)).toBe('1.0 GiB');
		expect(formatBytes(100 * 1024 ** 3)).toBe('100.0 GiB');
	});

	it('clamps negative values to zero rather than showing a negative size', () => {
		expect(formatBytes(-5)).toBe('0 B');
	});
});

describe('formatWhen', () => {
	it('shows a dash for missing timestamps', () => {
		expect(formatWhen(null)).toBe('—');
		expect(formatWhen(undefined)).toBe('—');
		expect(formatWhen(Number.NaN)).toBe('—');
	});

	it('formats an epoch timestamp as a local date and time', () => {
		const shown = formatWhen(1_700_000_000);
		expect(shown).toBe(new Date(1_700_000_000 * 1000).toLocaleString());
		expect(shown).toContain('2023');
	});
});

describe('hasReportedStorage', () => {
	const storage = (over: Partial<Parameters<typeof hasReportedStorage>[0]>) => ({
		supported: true,
		total_bytes: 1000,
		used_bytes: 400,
		free_bytes: 600,
		file_count: 3,
		...over
	});

	it('is false when the printer does not support or has no storage values', () => {
		expect(hasReportedStorage(storage({ supported: false }))).toBe(false);
		expect(hasReportedStorage(storage({
			total_bytes: null, used_bytes: null, free_bytes: null, file_count: null
		}))).toBe(false);
	});

	it('is true when any supported storage value is present', () => {
		expect(hasReportedStorage(storage({}))).toBe(true);
		expect(hasReportedStorage(storage({
			total_bytes: null, used_bytes: null, free_bytes: null, file_count: null
		}))).toBe(false);
		expect(hasReportedStorage(storage({
			total_bytes: null, used_bytes: null, free_bytes: null, file_count: 2
		}))).toBe(true);
	});
});
