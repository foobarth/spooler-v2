import { rmSync } from 'node:fs';

// Remove the fresh mock data folder a run created itself. A folder named by
// MOCK_DATA belongs to the caller, so it is left alone.
export default async function globalTeardown() {
	const dir = process.env.SPOOLER_E2E_OWN_DATA;
	if (dir) rmSync(dir, { recursive: true, force: true });
}
