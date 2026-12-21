import { existsSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { defineConfig } from '@playwright/test';

// A browser test against the mock Spooler (scripts/mock_spooler.py): made-up
// printers and data, never a real printer. It serves the built interface from web/build,
// so run `npm run build` first. See web/README.md.
const PORT = 8090;

// Prefer a checkout's in-repo venv when it has one; CI installs into system Python.
const python =
	process.env.SPOOLER_PYTHON ?? (existsSync('../venv/bin/python') ? '../venv/bin/python' : 'python3');

// Every run gets its own mock data folder unless MOCK_DATA names one, so a
// mutating flow (a queued job, a toggled feature) cannot leak into the next run.
const ownData = !process.env.MOCK_DATA;
const dataDir = process.env.MOCK_DATA ?? join(tmpdir(), `spooler-e2e-mock-${process.pid}-${Date.now()}`);
if (ownData) process.env.SPOOLER_E2E_OWN_DATA = dataDir;

const quote = (value: string) => JSON.stringify(value);

export default defineConfig({
	testDir: 'e2e',
	timeout: 30_000,
	fullyParallel: false,
	workers: 1,
	reporter: [['list']],
	use: {
		baseURL: `http://127.0.0.1:${PORT}`,
		screenshot: 'only-on-failure',
		// A machine that already has a browser can point at it: PLAYWRIGHT_CHROMIUM=/path/to/chrome
		launchOptions: process.env.PLAYWRIGHT_CHROMIUM ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM } : {}
	},
	outputDir: 'e2e/results',
	globalTeardown: './e2e/global-teardown.ts',
	webServer: {
		command: `${quote(python)} ${quote('../scripts/mock_spooler.py')} --port ${PORT} --data ${quote(dataDir)}`,
		url: `http://127.0.0.1:${PORT}/login`,
		reuseExistingServer: false,
		timeout: 60_000
	}
});
