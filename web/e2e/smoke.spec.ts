import { test, expect, type Page } from '@playwright/test';
import { PASSWORD, signIn, watch } from './helpers';

const PAGES = [
	'/', '/queue', '/requests', '/spools', '/stats', '/service', '/me', '/settings',
	'/settings/api', '/settings/backup', '/settings/buttons', '/settings/features', '/settings/integrations',
	'/settings/notifications', '/settings/password', '/settings/printers', '/settings/users'
];

for (const user of ['boss', 'emma']) {
	test(`${user}: every page opens without a fault`, async ({ page }) => {
		await signIn(page, user);
		const faults = watch(page);
		const seen: Record<string, string[]> = {};
		for (const path of PAGES) {
			faults.length = 0;
			await page.goto(path);
			await page.waitForLoadState('networkidle');
			await expect(page.locator('main').first()).toBeVisible();
			seen[path] = [...faults];
		}
		expect(Object.fromEntries(Object.entries(seen).filter(([, f]) => f.length))).toEqual({});
	});
}

// The app registers its service worker on every page; blocking it for this test lets
// page.route mock /api/ui and the plugin actions without the worker's own fetch in the way.
test.describe('plugin slots', () => {
	test.use({ serviceWorkers: 'block' });

	test('draw on the printer card and the print page, and press with their context', async ({ page }) => {
		await signIn(page, 'boss');
		const history = (await (await page.request.get('/api/history')).json()) as { id: string }[];
		const printId = history[0].id;
		const slots = [
			{
				slot: 'printer.card.actions', plugin_id: 'dryer', key: 'mock-cc1', permission: 'printer.control',
				components: [{ component: 'button', data: { label: 'Power off', action: 'power_off', icon: 'power' } }]
			},
			{
				slot: 'printer.card.actions', plugin_id: 'dryer', key: 'mock-cc1', permission: 'printer.control',
				components: [{ component: 'button', data: { label: 'Dry 4 h', action: 'dry_now' } }]
			},
			{
				slot: 'printer.card.status', plugin_id: 'dryer', key: 'mock-cc1', permission: 'view',
				components: [{ component: 'text', data: { text: 'Drying, 2 h left', tone: 'info', icon: 'thermometer' } }]
			},
			{
				slot: 'print.page.facts', plugin_id: 'energy', key: printId, permission: 'view',
				components: [{ component: 'kv', data: { rows: [{ label: 'Energy', value: '0.42 kWh' }] } }]
			},
			{
				slot: 'print.page.section', plugin_id: 'energy', key: printId, permission: 'view',
				components: [
					{ component: 'text', data: { text: 'Monthly total' } },
					{ component: 'button', data: { label: 'Refresh', action: 'refresh_energy', icon: 'refresh-cw' } }
				]
			}
		];
		await page.route('**/api/ui', (route) => route.fulfill({ json: { contract: 1, slots } }));
		let cardPressed: unknown = null;
		await page.route('**/api/plugins/dryer/actions/power_off', async (route) => {
			cardPressed = route.request().postDataJSON();
			await route.fulfill({ json: { ok: true, message: 'Powered off' } });
		});
		let pressed: unknown = null;
		await page.route('**/api/plugins/energy/actions/refresh_energy', async (route) => {
			pressed = route.request().postDataJSON();
			await route.fulfill({ json: { ok: true, message: 'Refreshed' } });
		});

		await page.goto('/');
		await expect(page.getByText('Drying, 2 h left')).toBeVisible();
		await expect(page.getByRole('button', { name: 'Power off' })).toBeVisible();
		await expect(page.getByRole('button', { name: 'Dry 4 h' })).toBeVisible();
		await page.getByRole('button', { name: 'Power off' }).click();
		await expect.poll(() => cardPressed).toEqual({ printer_id: 'mock-cc1' });

		// At 360 px one card action stays visible; the rest are in the "⋯" menu.
		await page.setViewportSize({ width: 360, height: 800 });
		await expect(page.getByRole('button', { name: 'Power off' })).toBeVisible();
		await expect(page.getByRole('button', { name: 'Dry 4 h' })).toHaveCount(0);
		await page.getByRole('button', { name: 'More actions' }).click();
		await expect(page.getByRole('menuitem', { name: 'Dry 4 h' })).toBeVisible();
		await page.keyboard.press('Escape');

		await page.goto(`/stats/print?id=${printId}`);
		await expect(page.getByText('0.42 kWh')).toBeVisible();
		await expect(page.getByText('Monthly total')).toBeVisible();
		await page.getByRole('button', { name: 'Refresh' }).click();
		await expect.poll(() => pressed).toEqual({ print_id: printId });
	});
});

test('a user without the permission gets "no access" on admin pages and does not see them in Settings', async ({ page }) => {
	await signIn(page, 'emma');
	for (const path of ['/settings/users', '/settings/api', '/settings/backup', '/settings/integrations']) {
		await page.goto(path);
		await expect(page.getByText("You don't have access to this page")).toBeVisible();
	}
	await page.goto('/settings');
	await expect(page.getByText('Users and roles')).toHaveCount(0);
	await expect(page.getByText('API access')).toHaveCount(0);
});

test("a request someone makes shows up in the Inbox count on the Printers page", async ({ page, browser }) => {
	await signIn(page, 'boss');
	await page.goto('/');
	const inbox = page.getByText('Inbox', { exact: true }).locator('xpath=..');
	await expect(inbox).toContainText('0 waiting');
	const emma = await (await browser.newContext()).newPage();
	await signIn(emma, 'emma');
	const r = await emma.request.post('/api/requests', { data: { title: 'Garmin mount', url: 'https://example.com/model', quantity: 1 } });
	expect(r.ok()).toBeTruthy();
	await page.reload();
	await expect(inbox).toContainText('1 waiting');
});

// Everything a thumb needs must be inside its card, its dialog and the screen (docs/design.md: 360 px).
const cutOff = (page: Page) =>
	page.evaluate(() => {
		const out: string[] = [];
		for (const el of document.querySelectorAll('main :is(a, button, input, select), [role=dialog] :is(a, button, input, select)')) {
			const box = el.getBoundingClientRect();
			if (!box.width || !box.height) continue;
			let edge = document.documentElement.clientWidth;
			for (let p = el.parentElement; p; p = p.parentElement) {
				if (getComputedStyle(p).overflowX !== 'visible') edge = Math.min(edge, p.getBoundingClientRect().right);
			}
			if (box.right > edge + 1) out.push(`${el.tagName} ${el.getAttribute('aria-label') ?? el.textContent?.trim().slice(0, 30)} (+${Math.round(box.right - edge)} px)`);
		}
		return out;
	});

test.describe('at 360 px no control is cut off', () => {
	test.use({ viewport: { width: 360, height: 800 } });

	test('on Users and roles', async ({ page }) => {
		await signIn(page, 'boss');
		await page.goto('/settings/users');
		await expect(page.getByLabel('Role of emma')).toBeVisible();
		expect(await cutOff(page)).toEqual([]);
	});

	test('in the list of prints, so each result can be read', async ({ page }) => {
		await signIn(page, 'boss');
		await page.goto('/stats');
		await page.getByRole('tab', { name: 'Prints', exact: true }).click();
		await expect(page.locator('a[href^="/stats/print?id="]').first()).toBeVisible();
		expect(await cutOff(page)).toEqual([]);
	});

	test('on any tab of Advanced control', async ({ page }) => {
		await signIn(page, 'boss');
		await page.goto('/');
		// The CC2 has every tab; which ones a printer gets follows its capabilities.
		await page.getByRole('button', { name: 'Advanced control' }).last().click();
		await page.getByRole('button', { name: 'Continue' }).click();
		const tabs = page.getByRole('dialog').getByRole('tab');
		await expect(tabs.first()).toBeVisible();
		for (const tab of await tabs.all()) {
			await tab.click();
			expect(await cutOff(page), (await tab.textContent()) ?? '').toEqual([]);
		}
	});
});

test('every switch in Settings has a name', async ({ page }) => {
	await signIn(page, 'boss');
	for (const path of ['/settings/integrations', '/settings/notifications']) {
		await page.goto(path);
		await page.waitForLoadState('networkidle');
		for (const group of await page.locator('main details').all()) await group.evaluate((d: HTMLDetailsElement) => (d.open = true));
		await expect(page.getByRole('switch').first()).toBeVisible();
		await expect(page.getByRole('switch', { name: /^$/ }), path).toHaveCount(0);
	}
});
