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

// Shows a mock printer in a state that takes minutes to reach for real: its live messages pass
// through with the given fields laid over them. What the page sends to change a print (a speed)
// is kept from the mock and handed to onSend.
export async function dress(page: Page, id: string, onSend?: (msg: Record<string, unknown>) => void) {
	let over: Record<string, unknown> = {};
	let last: Record<string, unknown> | null = null;
	let push: ((text: string) => void) | null = null;
	const message = () => JSON.stringify({ type: 'printer_update', printer: { ...last, ...over } });
	await page.routeWebSocket(/\/ws$/, (ws) => {
		const server = ws.connectToServer();
		push = (text) => ws.send(text);
		ws.onMessage((m) => {
			const msg = JSON.parse(String(m));
			onSend?.(msg);
			if (!/speed/.test(String(m))) server.send(m);
		});
		server.onMessage((m) => {
			const msg = JSON.parse(String(m));
			if (msg.type !== 'printer_update' || msg.printer.id !== id) return ws.send(m);
			last = msg.printer;
			ws.send(message());
		});
	});
	return async (fields: Record<string, unknown>) => {
		over = fields;
		while (!last || !push) await page.waitForTimeout(50);
		(push as (text: string) => void)(message());
	};
}
