import type { Page } from '@playwright/test';

// The mock Spooler's users (scripts/mock/seed.py): boss is an admin, emma is a family member.
export const PASSWORD = 'secret12';

export async function signIn(page: Page, user: string) {
	await page.goto('/login');
	await page.getByLabel(/user/i).fill(user);
	await page.getByLabel(/password/i).first().fill(PASSWORD);
	await page.getByRole('button', { name: /sign in|log in/i }).click();
	await page.waitForURL((u) => !u.pathname.startsWith('/login'));
}

// What a person would call a fault: a console error, a script error or a call the server refused.
export function watch(page: Page) {
	const faults: string[] = [];
	page.on('console', (m) => m.type() === 'error' && faults.push(`console: ${m.text()}`));
	page.on('pageerror', (e) => faults.push(`page error: ${e.message}`));
	page.on('response', (r) => r.status() >= 400 && faults.push(`${r.status()} ${new URL(r.url()).pathname}`));
	return faults;
}
