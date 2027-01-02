import { test, expect, type Page } from '@playwright/test';
import { PASSWORD, dress, signIn, watch } from './helpers';

// A page may ask again just as a test ends (a reload after Save). A page.route handler still
// reading that answer would then fail a test that has passed, so the handlers are let go first.
test.afterEach(async ({ page }) => {
	await page.unrouteAll({ behavior: 'ignoreErrors' });
});

const PAGES = [
	'/', '/queue', '/requests', '/spools', '/stats', '/service', '/me', '/settings',
	'/settings/account', '/settings/api', '/settings/appearance', '/settings/backup', '/settings/buttons',
	'/settings/camera', '/settings/features', '/settings/integrations', '/settings/mqtt',
	'/settings/notifications', '/settings/password', '/settings/plugins', '/settings/printers',
	'/settings/server', '/settings/shared-destinations', '/settings/slicer', '/settings/spoolman', '/settings/users'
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

test.describe('an unreadable users file', () => {
	test.use({ serviceWorkers: 'block' });

	test('the sign-in page says so instead of opening setup', async ({ page }) => {
		await page.route('**/api/auth-status', (route) =>
			route.fulfill({ json: { setup_required: false, users_error: "The users file could not be read. Check Spooler's logs." } })
		);
		await page.goto('/login');
		await expect(page.getByRole('heading', { name: 'Sign in unavailable', exact: true })).toBeVisible();
		await expect(page.getByRole('alert')).toContainText('The users file could not be read.');
		await expect(page.getByRole('button', { name: 'Sign in', exact: true })).toHaveCount(0);
	});
});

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
	for (const path of ['/settings/users', '/settings/backup', '/settings/integrations', '/settings/mqtt', '/settings/spoolman', '/settings/slicer', '/settings/camera', '/settings/features', '/settings/server', '/settings/shared-destinations', '/settings/plugins']) {
		await page.goto(path);
		await expect(page.getByText("You don't have access to this page")).toBeVisible();
	}
	await page.goto('/settings');
	await expect(page.getByText('Users and roles')).toHaveCount(0);
	const nav = page.getByRole('navigation', { name: 'Settings sections' }).filter({ visible: true });
	await expect(nav.getByRole('link', { name: 'API access' })).toHaveCount(1);
	// People see their own API keys, but only API-key managers can create them.
	await page.goto('/settings/api');
	await expect(page.getByRole('heading', { name: 'API access', exact: true })).toBeVisible();
	await expect(page.getByText('Create a key', { exact: true })).toHaveCount(0);
});

test('Settings is a split view on wide screens and a stacked list on phones', async ({ page }) => {
	await page.setViewportSize({ width: 1400, height: 900 });
	await signIn(page, 'boss');
	await page.goto('/settings/notifications');
	const nav = page.getByRole('navigation', { name: 'Settings sections' }).filter({ visible: true });
	await expect(nav).toBeVisible();
	await expect(nav.getByRole('link', { name: 'Notifications' })).toHaveAttribute('aria-current', 'page');
	await expect(page.getByRole('link', { name: 'Back to Settings' })).toBeHidden();

	await page.setViewportSize({ width: 360, height: 800 });
	await expect(nav).toBeHidden();
	await expect(page.getByRole('link', { name: 'Back to Settings' })).toBeVisible();

	await page.goto('/settings');
	const list = page.getByRole('navigation', { name: 'Settings sections' }).filter({ visible: true });
	await expect(list).toBeVisible();
	await list.getByRole('link', { name: 'Appearance' }).click();
	await expect(page).toHaveURL(/\/settings\/appearance$/);
	await expect(page.getByRole('heading', { name: 'Appearance' })).toBeVisible();
});

test('Plugins filters by category and keeps plugin settings collapsed', async ({ page }) => {
	await signIn(page, 'boss');
	await page.goto('/settings/plugins');
	await page.waitForLoadState('networkidle');
	await expect(page.getByRole('heading', { name: 'Transports', exact: true })).toBeVisible();
	const toggles = page.locator('[data-slot="toggle-group-item"]');
	await toggles.filter({ hasText: /^Transports/ }).click();
	await expect(page.getByRole('heading', { name: 'Transports', exact: true })).toBeVisible();
	await expect(page.getByRole('heading', { name: 'Printer drivers', exact: true })).toHaveCount(0);
	await expect(page.getByRole('heading', { name: 'Other plugins', exact: true })).toHaveCount(0);
	await toggles.filter({ hasText: /^Printer drivers/ }).click();
	await expect(page.getByRole('heading', { name: 'Printer drivers', exact: true })).toBeVisible();
	await expect(page.getByRole('heading', { name: 'Transports', exact: true })).toHaveCount(0);
	await toggles.filter({ hasText: /^All$/ }).click();
	await expect(page.getByRole('heading', { name: 'Transports', exact: true })).toBeVisible();
	await expect(page.getByText(/Printer driver · cc2 · \d+ capabilities/)).toBeVisible();
	await expect(page.getByText('Read new files before they are printed', { exact: true })).toBeHidden();
	await page.getByRole('button', { name: /CC2/ }).first().click();
	await expect(page.getByText('Read new files before they are printed', { exact: true })).toBeVisible();
});

test('Forensics puts recent and saved evidence first and folds advanced diagnostics', async ({ page }) => {
	await signIn(page, 'boss');
	await page.goto('/settings/forensics');
	await page.waitForLoadState('networkidle');
	await expect(page.getByText('Recent timeline', { exact: true })).toBeVisible();
	await expect(page.getByText('Start a capture', { exact: true })).toBeHidden();
	await expect(page.getByText('Diagnostic captures', { exact: true })).toBeHidden();
	await page.locator('main details summary').filter({ hasText: 'Advanced diagnostics' }).click();
	await expect(page.getByText('Start a capture', { exact: true })).toBeVisible();
	await expect(page.getByText('Diagnostic captures', { exact: true })).toBeVisible();
	await expect(page.getByText(/Raw frames and notes are local/)).toBeVisible();
});

test.describe('API access empty state', () => {
	test.use({ serviceWorkers: 'block' });

	test('leads with Create a key when there are no keys and keeps the key list next to it', async ({ page }) => {
		await signIn(page, 'boss');
		let release!: () => void;
		const gate = new Promise<void>((resolve) => (release = resolve));
		await page.route('**/api/api-tokens', async (route) => {
			if (route.request().method() !== 'GET') return route.continue();
			await gate;
			return route.fulfill({ json: { tokens: [] } });
		});
		await page.goto('/settings/api');
		await expect(page.getByText('Create a key', { exact: true })).toHaveCount(0);
		release();
		await page.waitForLoadState('networkidle');
		await expect(page.getByText('API keys', { exact: true })).toHaveCount(0);
		await expect(page.getByText('Create a key', { exact: true })).toBeVisible();
		const allowBox = (await page.getByText('Allow API access', { exact: true }).boundingBox())!;
		const createBox = (await page.getByText('Create a key', { exact: true }).boundingBox())!;
		expect(createBox.y).toBeLessThan(allowBox.y);
		const tokens = [{ id: 't1', name: 'Test key', hint: 'spl_…', scope: 'read', printers: '*', created: '2026-01-01T00:00:00', last_used: null }];
		await page.unroute('**/api/api-tokens');
		await page.route('**/api/api-tokens', (route) => {
			if (route.request().method() === 'GET') return route.fulfill({ json: { tokens } });
			if (route.request().method() === 'POST') return route.fulfill({ json: { key: 'spl_test', token: { id: 't2', name: 'New key', hint: 'spl_…', scope: 'read', printers: '*', created: '2026-01-01T00:00:00', last_used: null } } });
			return route.continue();
		});
		await page.reload();
		await page.waitForLoadState('networkidle');
		await expect(page.getByText('Test key', { exact: true })).toBeVisible();
		const keysBox = (await page.getByText('API keys', { exact: true }).boundingBox())!;
		const createAgain = (await page.getByText('Create a key', { exact: true }).boundingBox())!;
		expect(createAgain.y).toBeGreaterThan(keysBox.y);
		await page.getByLabel('Key name').fill('New key');
		await page.getByRole('button', { name: 'Create', exact: true }).click();
		await expect(page.getByText('spl_test', { exact: true })).toBeVisible();
		await expect(page.getByText('For a camera in Home Assistant', { exact: false })).toBeHidden();
		await page.getByText('How to connect this key', { exact: true }).click();
		await expect(page.getByText('For a camera in Home Assistant', { exact: false })).toBeVisible();
	});

	test('shows an error instead of the empty state when the key list fails to load', async ({ page }) => {
		await signIn(page, 'boss');
		await page.route('**/api/api-tokens', (route) =>
			route.request().method() === 'GET' ? route.fulfill({ status: 500, json: { error: 'boom' } }) : route.continue()
		);
		await page.goto('/settings/api');
		await page.waitForLoadState('networkidle');
		await expect(page.getByText('Could not load your keys.', { exact: true })).toBeVisible();
		await expect(page.getByText('Create a key', { exact: true })).toHaveCount(0);
		await page.unroute('**/api/api-tokens');
	});

	test('opens the connection help by default for a request-page key', async ({ page }) => {
		await signIn(page, 'boss');
		await page.route('**/api/api-tokens', (route) =>
			route.request().method() === 'GET' ? route.fulfill({ json: { tokens: [] } }) : route.continue()
		);
		await page.goto('/settings/api');
		await page.waitForLoadState('networkidle');
		await page.getByLabel('Key name').fill('Shop');
		await page.getByLabel('What the key may do').click();
		await page.getByRole('option', { name: 'Ask for prints (a request page or a web shop)' }).click();
		await page.getByRole('button', { name: 'Create', exact: true }).click();
		await expect(page.getByText('The request page: share this link.', { exact: false })).toBeVisible();
		await expect(page.getByText('How to connect this key', { exact: true })).toBeVisible();
		await page.unroute('**/api/api-tokens');
	});
	});

test('Settings search finds pages by keyword and feature, with keyboard navigation', async ({ page }) => {
	await page.setViewportSize({ width: 1400, height: 900 });
	await signIn(page, 'boss');
	await page.goto('/settings');
	const input = page.getByLabel('Search settings').filter({ visible: true });
	const results = page.getByRole('navigation', { name: 'Settings search results' });
	await input.fill('quiet hours');
	await expect(results.getByRole('option', { name: /Slicer & print requests/ })).toBeVisible();
	await input.fill('notify');
	await expect(results.getByRole('option', { name: /Notifications/ })).toBeVisible();
	await input.fill('camera');
	const options = results.getByRole('option');
	await expect(options.first()).toHaveAttribute('aria-selected', 'true');
	await input.press('ArrowDown');
	await expect(options.nth(1)).toHaveAttribute('aria-selected', 'true');
	await input.fill('e');
	const many = results.getByRole('option');
	const count = await many.count();
	expect(count).toBeGreaterThan(12);
	await input.press('ArrowUp');
	await input.press('ArrowDown');
	for (let i = 0; i < count; i++) await input.press('ArrowDown');
	const activeBox = (await many.nth(count - 1).boundingBox())!;
	expect(activeBox.y + activeBox.height).toBeLessThanOrEqual(900);
	await input.fill('camera');
	await input.press('ArrowDown');
	await expect(options.nth(1)).toHaveAttribute('aria-selected', 'true');
	await input.press('ArrowUp');
	await expect(options.first()).toHaveAttribute('aria-selected', 'true');
	await input.fill('obico');
	await expect(results).toBeVisible();
	await expect(results.getByRole('option', { name: /Camera & monitoring/ })).toBeVisible();
	await expect(results.getByRole('option', { name: /Spoolman/ })).toHaveCount(0);
	await input.press('Enter');
	await expect(page).toHaveURL(/\/settings\/camera$/);
	await expect(page.getByRole('heading', { name: 'Camera & monitoring', exact: true })).toBeVisible();
});

test('Settings search works on a phone and shows no match clearly', async ({ page }) => {
	await page.setViewportSize({ width: 360, height: 800 });
	await signIn(page, 'boss');
	await page.goto('/settings');
	await page.waitForLoadState('networkidle');
	const input = page.getByLabel('Search settings').filter({ visible: true });
	await input.fill('quiet hours');
	const results = page.getByRole('navigation', { name: 'Settings search results' });
	await expect(results.getByRole('option', { name: /Slicer & print requests/ })).toBeVisible();
	await input.fill('zzzz');
	await expect(page.getByText('No settings match “zzzz”.', { exact: true })).toBeVisible();
	await input.press('Escape');
	await expect(input).toHaveValue('');
	await expect(page.getByRole('navigation', { name: 'Settings sections' }).filter({ visible: true })).toBeVisible();
	await expect(page.getByText('Add, edit and remove printers.', { exact: true })).toBeVisible();
});

test('Settings search respects roles', async ({ page }) => {
	await signIn(page, 'emma');
	await page.goto('/settings');
	const input = page.getByLabel('Search settings').filter({ visible: true });
	await input.fill('users and roles');
	await expect(page.getByText('No settings match “users and roles”.', { exact: true })).toBeVisible();
	await input.fill('notifications');
	await expect(page.getByRole('navigation', { name: 'Settings search results' }).getByRole('option', { name: /Notifications/ })).toBeVisible();
});

test('Settings search works in dark mode at 360 px', async ({ page }) => {
	await page.setViewportSize({ width: 360, height: 800 });
	await page.emulateMedia({ colorScheme: 'dark' });
	await signIn(page, 'boss');
	await page.goto('/settings');
	await page.waitForLoadState('networkidle');
	const input = page.getByLabel('Search settings').filter({ visible: true });
	await input.fill('firmware');
	const results = page.getByRole('navigation', { name: 'Settings search results' });
	await expect(results.getByRole('option', { name: /Printers/ })).toBeVisible();
	expect(await cutOff(page)).toEqual([]);
});

test('on a phone the printer card header sits above the picture and hides the wide overlay', async ({ page }) => {
	await page.setViewportSize({ width: 360, height: 800 });
	await signIn(page, 'boss');
	await page.goto('/');
	await page.waitForLoadState('networkidle');
	const card = page.locator('[data-slot="card"]').filter({ hasText: 'Mock CC1' }).first();
	const mobileHead = card.locator('.mobile-head');
	const wideHead = card.locator('.picture-head');
	await expect(mobileHead).toBeVisible();
	await expect(wideHead).toBeHidden();
	const headBox = await mobileHead.boundingBox();
	const pictureBox = await card.locator('.picture').boundingBox();
	expect(headBox && pictureBox).toBeTruthy();
	expect(headBox!.y + headBox!.height).toBeLessThanOrEqual(pictureBox!.y + 1);
	await page.setViewportSize({ width: 1400, height: 900 });
	await expect(wideHead).toBeVisible();
	await expect(mobileHead).toBeHidden();
});

test('on a phone a long state badge shrinks instead of crushing the title', async ({ page }) => {
	await page.setViewportSize({ width: 360, height: 800 });
	await signIn(page, 'boss');
	const show = await dress(page, 'mock-cc1');
	await page.goto('/');
	await show({
		state: 'preparing',
		phase: 'Recovering after power loss',
		filename: 'a-really-long-file-name-for-the-shelf-bracket.gcode',
		firmware_tested: false,
		firmware_version: '9.9.9'
	});
	const card = page.locator('[data-slot="card"]').filter({ hasText: 'Mock CC1' }).first();
	const title = card.locator('.mobile-filename');
	await expect(title).toBeVisible();
	for (const width of [360, 320]) {
		await page.setViewportSize({ width, height: 800 });
		const box = await title.boundingBox();
		expect(box?.width ?? 0).toBeGreaterThan(90);
		expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
	}
});

test('a family user sees an Obico alert as plain text without a settings link', async ({ page }) => {
	await page.setViewportSize({ width: 360, height: 800 });
	await signIn(page, 'emma');
	const show = await dress(page, 'mock-cc1');
	await page.goto('/');
	await show({
		state: 'printing',
		filename: 'hook.gcode',
		progress: 42,
		spaghetti: { state: 'alert', at: 1_700_000_000 },
		firmware_tested: false,
		firmware_version: '9.9.9'
	});
	const card = page.locator('[data-slot="card"]').filter({ hasText: 'Mock CC1' }).first();
	await card.getByRole('button', { name: /^2 alerts:/ }).click();
	const menu = page.getByRole('menu');
	await expect(menu.getByText('Possible print failure')).toBeVisible();
	await expect(menu.getByRole('menuitem', { name: /Possible print failure/ })).toHaveCount(0);
	await expect(menu.getByRole('menuitem', { name: /Firmware untested/ })).toBeVisible();
});

test('each integration page owns its switches and fields', async ({ page }) => {
	await signIn(page, 'boss');
	const pages: [string, string[], string[], string[]][] = [
		['/settings/mqtt', ['MQTT integration'], ['MQTT broker address'], ['Spoolman URL']],
		['/settings/spoolman', ['Spoolman integration', 'Canvas auto-link'], [], ['Spoolman URL', 'Slicer URL']],
		['/settings/slicer', ['Print queue', 'Upload from slicer', 'Print requests', 'Quiet hours window enabled'], [], ['Spoolman URL', 'Queue starts only inside quiet hours']],
		['/settings/camera', ['Camera', 'Print pictures', 'Spaghetti detection', 'Picture collection'], [], ['Detector address (Obico ML API)', 'Folder for the pictures (full path, empty = off)', 'MQTT broker address']],
		['/settings/features', ['Statistics', 'Service logbook'], [], ['New version notice']],
		['/settings/server', ['New version notice'], [], ['Slicer URL']]
	];
	for (const [path, switches, fields, absent] of pages) {
		await page.goto(path);
		await page.waitForLoadState('networkidle');
		for (const name of switches) await expect(page.getByRole('switch', { name, exact: true }), `${path}: ${name}`).toBeVisible();
		for (const label of fields) await expect(page.getByLabel(label, { exact: true }), `${path}: ${label}`).toBeVisible();
		for (const label of absent) await expect(page.getByLabel(label, { exact: true }), `${path}: ${label}`).toHaveCount(0);
		for (const details of await page.locator('main details').all()) await expect(details.locator('summary')).toHaveText('Show advanced');
	}
});

test('feature setup is shown only while on, with Show advanced and Review when configured', async ({ page }) => {
	await signIn(page, 'boss');
	const restore = async () => {
		await page.request.patch('/api/features', { data: { key: 'spaghetti_detection', enabled: false } });
		await page.request.patch('/api/features', { data: { key: 'mqtt_integration', enabled: true } });
		await page.request.patch('/api/features', { data: { key: 'notify_mqtt', enabled: true } });
		await page.request.patch('/api/features', { data: { key: 'dataset_collection', enabled: false } });
		await page.request.patch('/api/features', { data: { key: 'spoolman', enabled: false } });
		await page.request.patch('/api/features', { data: { key: 'slicer_upload', enabled: false } });
		await page.request.patch('/api/integrations', { data: { clear: ['spaghetti.url', 'spaghetti.spooler_url', 'spaghetti.token', 'dataset.dir', 'spoolman.auth_user', 'spoolman.auth_pass'] } });
	};
	try {
		await page.request.patch('/api/features', { data: { key: 'spaghetti_detection', enabled: false } });
		await page.request.patch('/api/integrations', { data: { clear: ['spaghetti.url', 'spaghetti.spooler_url', 'spaghetti.token'] } });
		await page.goto('/settings/camera');
		await page.waitForLoadState('networkidle');
		await expect(page.getByLabel('Detector address (Obico ML API)', { exact: true })).toHaveCount(0);
		const spaghetti = page.getByRole('switch', { name: 'Spaghetti detection', exact: true });
		await spaghetti.click();
		await expect(page.getByLabel('Detector address (Obico ML API)', { exact: true })).toBeVisible();
		await expect(page.getByLabel('Sensitivity: confidence % that counts (10-95)', { exact: true })).toBeHidden();
		await page.getByText('Show advanced', { exact: true }).click();
		await expect(page.getByLabel('Sensitivity: confidence % that counts (10-95)', { exact: true })).toBeVisible();
		await page.getByLabel('Detector address (Obico ML API)', { exact: true }).fill('http://ml.example:3333');
		const card = page.locator('[data-slot="card"]').filter({ has: page.getByLabel('Detector address (Obico ML API)') });
		await card.getByRole('button', { name: 'Save', exact: true }).click();
		await expect(page.getByText('Saved', { exact: true })).toBeVisible();
		await spaghetti.click();
		await expect(page.getByLabel('Detector address (Obico ML API)', { exact: true })).toHaveCount(0);
		await expect(page.getByText('Configured · saved settings are kept while this is off', { exact: true })).toBeVisible();
		await page.getByRole('button', { name: 'Review', exact: true }).click();
		await expect(page.getByRole('button', { name: 'Hide', exact: true })).toBeVisible();
		const reviewCard = page.locator('[data-slot="card"]').filter({ has: page.getByText('This feature is off; turn it on above to change these settings.', { exact: true }) });
		await expect(reviewCard.getByLabel('Detector address (Obico ML API)', { exact: true })).toHaveValue('http://ml.example:3333');
		await expect(reviewCard.getByRole('button', { name: 'Save', exact: true })).toHaveCount(0);
		await expect(reviewCard.getByLabel('Detector address (Obico ML API)', { exact: true })).toBeDisabled();
		await page.getByRole('button', { name: 'Hide', exact: true }).click();
		await expect(page.getByLabel('Detector address (Obico ML API)', { exact: true })).toHaveCount(0);
		await page.getByRole('button', { name: 'Review', exact: true }).click();
		await expect(page.getByLabel('Detector address (Obico ML API)', { exact: true })).toBeDisabled();
		// Turning the feature on leaves review; turning it off again starts collapsed.
		await spaghetti.click();
		await expect(page.getByLabel('Detector address (Obico ML API)', { exact: true })).toBeEnabled();
		await spaghetti.click();
		await expect(page.getByLabel('Detector address (Obico ML API)', { exact: true })).toHaveCount(0);

		await page.goto('/settings/mqtt');
		await page.waitForLoadState('networkidle');
		const mqtt = page.getByRole('switch', { name: 'MQTT integration', exact: true });
		await expect(page.getByLabel('MQTT broker address', { exact: true })).toBeVisible();
		await mqtt.click();
		await expect(page.getByLabel('MQTT broker address', { exact: true })).toHaveCount(0);
		await mqtt.click();
		await expect(page.getByLabel('MQTT broker address', { exact: true })).toBeVisible();

		await page.goto('/settings/slicer');
		await page.waitForLoadState('networkidle');
		await expect(page.getByLabel('Slicer URL', { exact: true })).toHaveCount(0);
		await page.getByRole('switch', { name: 'Upload from slicer', exact: true }).click();
		await page.getByRole('alertdialog').getByRole('button', { name: 'Enable' }).click();
		await expect(page.getByLabel('Slicer URL', { exact: true })).toBeVisible();
		await expect(page.locator('main details')).toHaveCount(0);
		await expect(page.getByLabel('Start (HH:MM)', { exact: true })).toHaveCount(0);
		await page.getByRole('switch', { name: 'Quiet hours window enabled', exact: true }).click();
		await expect(page.getByLabel('Start (HH:MM)', { exact: true })).toBeVisible();

		await page.goto('/settings/camera');
		await page.waitForLoadState('networkidle');
		await expect(page.getByLabel('Folder for the pictures (full path, empty = off)', { exact: true })).toHaveCount(0);
		await page.getByRole('switch', { name: 'Picture collection', exact: true }).click();
		await expect(page.getByLabel('Folder for the pictures (full path, empty = off)', { exact: true })).toBeVisible();

		await page.goto('/settings/spoolman');
		await page.waitForLoadState('networkidle');
		await expect(page.getByLabel('Spoolman URL', { exact: true })).toHaveCount(0);
		await page.getByRole('switch', { name: 'Spoolman integration', exact: true }).click();
		await expect(page.getByLabel('Spoolman URL', { exact: true })).toBeVisible();
		await page.getByText('Show advanced', { exact: true }).click();
		await expect(page.getByLabel('Basic auth username (optional)', { exact: true })).toBeVisible();
	} finally {
		await restore();
	}
});

test('Notifications starts with a destination empty state and previews collapsed events', async ({ page }) => {
	await signIn(page, 'boss');
	await page.goto('/settings/notifications');
	await page.waitForLoadState('networkidle');
	await expect(page.getByRole('heading', { name: 'Notifications', exact: true })).toBeVisible();
	await expect(page.getByText('My destinations', { exact: true })).toBeVisible();
	await expect(page.getByText('Choose where your notifications go', { exact: true })).toBeVisible();
	await expect(page.getByText('These events apply to all of your destinations.', { exact: false })).toBeVisible();
	await expect(page.getByRole('heading', { name: 'Print progress', exact: true })).toHaveCount(0);
	// Events save immediately; there is no page-level Save button.
	await expect(page.getByRole('button', { name: 'Save', exact: true })).toHaveCount(0);
	await page.getByRole('button', { name: 'Preview events', exact: true }).press('Enter');
	await expect(page.getByRole('button', { name: 'Important only', exact: true })).toBeFocused();
	await expect(page.getByRole('button', { name: 'Save', exact: true })).toHaveCount(0);
	await expect(page.getByRole('heading', { name: 'Print progress', exact: true })).toBeVisible();
	await expect(page.getByRole('switch', { name: 'Print complete', exact: true })).toBeVisible();
	await page.getByRole('button', { name: 'Important only', exact: true }).click();
	await expect(page.getByRole('button', { name: 'Important only', exact: true })).toHaveAttribute('aria-pressed', 'true');
	await page.getByRole('button', { name: 'Problems', exact: true }).click();
	await expect(page.getByRole('switch', { name: 'Print error', exact: true })).toBeVisible();
	await page.getByRole('button', { name: 'Problems', exact: true }).click();
	await expect(page.getByRole('switch', { name: 'Print error', exact: true })).toHaveCount(0);
	await page.getByRole('button', { name: 'Print progress', exact: true }).click();
	await expect(page.getByRole('switch', { name: 'Print complete', exact: true })).toHaveCount(0);
	await expect(page.locator('main details')).toHaveCount(0);
});

test.describe('notification and feature switch saving', () => {
	test.use({ serviceWorkers: 'block' });

	test('event switches save immediately, disable while saving, and revert on failure', async ({ page }) => {
		await signIn(page, 'boss');
		await page.goto('/settings/notifications');
		await page.waitForLoadState('networkidle');
		await page.getByRole('button', { name: 'Preview events', exact: true }).click();
		const sw = page.getByRole('switch', { name: 'Print complete', exact: true });
		const before = await sw.isChecked();
		let release!: () => void;
		const gate = new Promise<void>((resolve) => (release = resolve));
		let fail = false;
		await page.route('**/api/my-notifications', async (route) => {
			if (route.request().method() !== 'POST') return route.continue();
			await gate;
			if (fail) return route.fulfill({ status: 500, json: { error: 'nope' } });
			return route.continue();
		});
		await sw.click();
		await expect(sw).toBeDisabled();
		release();
		await expect(sw).not.toBeDisabled();
		await expect(sw).toBeChecked({ checked: !before });
		await page.unroute('**/api/my-notifications');
		await page.route('**/api/my-notifications', (route) =>
			route.request().method() === 'POST' ? route.fulfill({ status: 500, json: { error: 'nope' } }) : route.continue()
		);
		await sw.click();
		await expect(page.getByText('nope', { exact: true })).toBeVisible();
		await expect(sw).toHaveCount(1);
		await expect(sw).toBeChecked({ checked: !before });
		await expect(sw).not.toBeDisabled();
	});

	test('a failed feature switch reverts and tells the user', async ({ page }) => {
		await signIn(page, 'boss');
		await page.route('**/api/features', (route) =>
			route.request().method() === 'PATCH' ? route.fulfill({ status: 500, json: { error: 'nope' } }) : route.continue()
		);
		await page.goto('/settings/features');
		await page.waitForLoadState('networkidle');
		const sw = page.getByRole('switch', { name: 'Statistics', exact: true });
		const before = await sw.isChecked();
		await sw.click();
		await expect(page.getByText('nope', { exact: true })).toBeVisible();
		await expect(sw).toBeChecked({ checked: before });
		await expect(sw).not.toBeDisabled();
	});

	test('a failed destination enable switch reverts and tells the user', async ({ page }) => {
		await signIn(page, 'boss');
		const mine = await page.request.post('/api/my-destinations', {
			data: { transport: 'ntfy', name: 'Toggle e2e', values: { url: 'https://ntfy.example', topic: 'toggle-e2e' } }
		});
		expect(mine.ok()).toBeTruthy();
		const id = ((await mine.json()) as { destination: { id: string } }).destination.id;
		try {
			await page.route('**/api/my-destinations/*', (route) =>
				route.request().method() === 'PATCH' ? route.fulfill({ status: 500, json: { error: 'nope' } }) : route.continue()
			);
			await page.goto('/settings/notifications');
			await page.waitForLoadState('networkidle');
			const card = page.locator('[data-slot="card"]').filter({ hasText: 'Toggle e2e' }).first();
			const sw = card.getByRole('switch', { name: 'Toggle e2e on' });
			const before = await sw.isChecked();
			await sw.click();
			await expect(page.getByText('nope', { exact: true })).toBeVisible();
			await expect(sw).toBeChecked({ checked: before });
			await expect(sw).not.toBeDisabled();
		} finally {
			await page.request.delete(`/api/my-destinations/${id}`);
		}
	});
});

test('Notifications shows events directly when a destination exists', async ({ page }) => {
	await signIn(page, 'boss');
	const mine = await page.request.post('/api/my-destinations', {
		data: { transport: 'ntfy', name: 'Events visible e2e', values: { url: 'https://ntfy.example', topic: 'events-visible-e2e' } }
	});
	expect(mine.ok()).toBeTruthy();
	const id = ((await mine.json()) as { destination: { id: string } }).destination.id;
	try {
		await page.goto('/settings/notifications');
		await page.waitForLoadState('networkidle');
		await expect(page.getByRole('heading', { name: 'Print progress', exact: true })).toBeVisible();
		await expect(page.getByRole('switch', { name: 'Print complete', exact: true })).toBeVisible();
	} finally {
		await page.request.delete(`/api/my-destinations/${id}`);
	}
});

test('Shared destinations edits destinations and shared events', async ({ page }) => {
	await signIn(page, 'boss');
	await page.goto('/settings/shared-destinations');
	await page.waitForLoadState('networkidle');
	await expect(page.getByRole('heading', { name: 'Shared destinations', exact: true })).toBeVisible();
	const destinationsTab = page.getByRole('tab', { name: /^Destinations \(\d+\)$/ });
	const eventsTab = page.getByRole('tab', { name: /^Shared events \(\d+ on\)$/ });
	await expect(destinationsTab).toHaveAttribute('aria-selected', 'true');
	await expect(eventsTab).toHaveAttribute('aria-selected', 'false');
	await expect(page.getByRole('heading', { name: 'Print progress', exact: true })).toHaveCount(0);
	await expect(page.locator('main details')).toHaveCount(0);
	// Adding a destination opens its field card; saving its topic works.
	await page.getByRole('button', { name: 'Add destination', exact: true }).click();
	const dialog = page.getByRole('dialog');
	await dialog.getByLabel('Transport').selectOption('ntfy');
	await dialog.getByLabel('Name').fill('E2E ntfy');
	await dialog.getByRole('button', { name: 'Add', exact: true }).click();
	await expect(page.getByText('E2E ntfy', { exact: true })).toBeVisible();
	const card = page.locator('[data-slot="card"]').filter({ hasText: 'E2E ntfy' }).first();
	await card.getByLabel('ntfy topic', { exact: true }).fill('e2e-topic');
	await card.getByRole('button', { name: 'Save', exact: true }).click();
	await expect(page.getByText('Saved', { exact: true })).toBeVisible();
	await card.getByRole('button', { name: 'Delete', exact: true }).click();
	await page.getByRole('alertdialog').getByRole('button', { name: 'Delete', exact: true }).click();
	await expect(page.getByText('E2E ntfy', { exact: true })).toHaveCount(0);
	// Shared events are a separate view, with the shared-scope wording and a link to personal events.
	await eventsTab.click();
	await expect(eventsTab).toHaveAttribute('aria-selected', 'true');
	await expect(page).toHaveURL(/\/settings\/shared-destinations\?tab=events$/);
	const scopeLine = page.getByText('These events go to every shared destination.', { exact: false });
	await expect(scopeLine).toBeVisible();
	await expect(scopeLine.getByRole('link', { name: 'Notifications', exact: true })).toBeVisible();
	await expect(page.getByRole('heading', { name: 'Print progress', exact: true })).toBeVisible();
	await expect(page.locator('main details')).toHaveCount(0);
});

test('Shared destinations uses presets and collapsed groups', async ({ page }) => {
	await signIn(page, 'boss');
	const before = (await (await page.request.get('/api/shared-notifications')).json()) as {
		events: Record<string, { enabled: boolean }>;
	};
	try {
		await page.goto('/settings/shared-destinations');
		await page.waitForLoadState('networkidle');
		await page.getByRole('tab', { name: /^Shared events/ }).click();
		await expect(page.getByRole('heading', { name: 'Print progress', exact: true })).toBeVisible();
		await page.getByRole('button', { name: 'Important only', exact: true }).click();
		await expect(page.getByRole('button', { name: 'Important only', exact: true })).toHaveAttribute('aria-pressed', 'true');
		await expect(page.getByText('2 of 4 on', { exact: true })).toBeVisible();
		await page.getByRole('button', { name: 'Everything', exact: true }).click();
		await expect(page.getByText('4 of 4 on', { exact: true })).toBeVisible();
		await page.getByRole('switch', { name: 'Layer checkpoint', exact: true }).click();
		await expect(page.getByRole('button', { name: 'Choose events', exact: true })).toHaveAttribute('aria-pressed', 'true');
		await expect(page.getByText('3 of 4 on', { exact: true })).toBeVisible();
		await page.getByRole('button', { name: 'Choose events', exact: true }).click();
		await expect(page.getByRole('switch', { name: 'Print error', exact: true })).toBeVisible();
		await expect(page.getByRole('button', { name: 'Save shared events', exact: true })).toHaveCount(0);
		await expect.poll(async () => {
			const current = (await (await page.request.get('/api/shared-notifications')).json()) as {
				events: Record<string, { enabled: boolean }>;
			};
			return [current.events.layer?.enabled, current.events.finished?.enabled, current.events.error?.enabled];
		}).toEqual([false, true, true]);
		await page.getByRole('button', { name: 'Print progress', exact: true }).click();
		await expect(page.getByRole('switch', { name: 'Layer checkpoint', exact: true })).toHaveCount(0);
		await expect(page.getByText('3 of 4 on', { exact: true })).toBeVisible();
	} finally {
		await page.request.post('/api/shared-notifications', { data: { events: before.events } });
	}
});

test.describe('Shared destinations empty state', () => {
	test.use({ serviceWorkers: 'block' });

	test('shows an empty state until one exists and keeps the two views separate', async ({ page }) => {
		await signIn(page, 'boss');
		await page.route('**/api/destinations', (route) =>
			route.request().method() === 'GET' ? route.fulfill({ json: { destinations: [] } }) : route.continue()
		);
		await page.goto('/settings/shared-destinations');
		await page.waitForLoadState('networkidle');
		await expect(page.getByRole('tab', { name: 'Destinations (0)', exact: true })).toHaveAttribute('aria-selected', 'true');
		await expect(page.getByText('Add your first shared destination', { exact: true })).toBeVisible();
		await expect(page.getByRole('heading', { name: 'Print progress', exact: true })).toHaveCount(0);
		await page.getByRole('tab', { name: /^Shared events/ }).click();
		await expect(page.getByText('These events go to every shared destination.', { exact: false })).toBeVisible();
		await expect(page.getByText('Add a shared destination first', { exact: true })).toBeVisible();
		await expect(page.getByRole('heading', { name: 'Print progress', exact: true })).toHaveCount(0);
		await page.getByRole('tab', { name: /^Destinations/ }).click();
		await expect(page.getByText('Add your first shared destination', { exact: true })).toBeVisible();
	});

	test('opens Shared events directly from a link and refreshes into the same tab', async ({ page }) => {
		await signIn(page, 'boss');
		await page.goto('/settings/shared-destinations?tab=events');
		await page.waitForLoadState('networkidle');
		await expect(page.getByRole('tab', { name: /^Shared events/ })).toHaveAttribute('aria-selected', 'true');
		await expect(page.getByText('These events go to every shared destination.', { exact: false })).toBeVisible();
		await expect(page.getByRole('heading', { name: 'Print progress', exact: true })).toBeVisible();
		await page.reload();
		await page.waitForLoadState('networkidle');
		await expect(page.getByRole('tab', { name: /^Shared events/ })).toHaveAttribute('aria-selected', 'true');
		await page.getByRole('tab', { name: /^Destinations/ }).click();
		await expect(page).not.toHaveURL(/tab=events/);
		await page.reload();
		await page.waitForLoadState('networkidle');
		await expect(page.getByRole('tab', { name: /^Destinations/ })).toHaveAttribute('aria-selected', 'true');
	});
});

test('Notifications edits a personal destination', async ({ page }) => {
	await signIn(page, 'boss');
	await page.goto('/settings/notifications');
	await page.waitForLoadState('networkidle');
	await page.getByRole('button', { name: 'Add destination' }).click();
	const dialog = page.getByRole('dialog');
	await dialog.getByLabel('Transport').selectOption('ntfy');
	await dialog.getByLabel('Name').fill('E2E personal');
	await dialog.getByRole('button', { name: 'Add', exact: true }).click();
	await expect(page.getByText('E2E personal', { exact: true })).toBeVisible();
	const card = page.locator('[data-slot="card"]').filter({ hasText: 'E2E personal' }).first();
	await card.getByLabel('Your ntfy topic', { exact: true }).fill('personal-topic');
	await card.getByRole('button', { name: 'Save', exact: true }).click();
	await expect(page.getByText('Saved', { exact: true })).toBeVisible();
	await card.getByRole('button', { name: 'Delete', exact: true }).click();
	await page.getByRole('alertdialog').getByRole('button', { name: 'Delete', exact: true }).click();
	await expect(page.getByText('E2E personal', { exact: true })).toHaveCount(0);
});

test('destination cards keep unsaved edits and can be renamed', async ({ page }) => {
	await signIn(page, 'boss');
	await page.goto('/settings/notifications');
	await page.waitForLoadState('networkidle');
	await page.getByRole('button', { name: 'Add destination', exact: true }).click();
	const dialog = page.getByRole('dialog');
	await dialog.getByLabel('Transport').selectOption('ntfy');
	await dialog.getByLabel('Name').fill('Edits e2e');
	await dialog.getByRole('button', { name: 'Add', exact: true }).click();
	const card = page.locator('[data-slot="card"]').filter({ hasText: 'Edits e2e' }).first();
	await card.getByLabel('Your ntfy topic', { exact: true }).fill('unsaved-topic');
	await card.getByRole('switch', { name: 'Edits e2e on' }).click();
	await expect(page.getByText('Saved', { exact: true })).toBeVisible();
	await expect(card.getByLabel('Your ntfy topic', { exact: true })).toHaveValue('unsaved-topic');
	await card.getByRole('button', { name: 'Rename', exact: true }).click();
	const editing = page.locator('[data-slot="card"]').filter({ has: page.getByLabel('Destination name', { exact: true }) }).first();
	await editing.getByLabel('Destination name', { exact: true }).fill('Renamed e2e');
	await editing.getByRole('button', { name: 'Save name', exact: true }).click();
	await expect(page.getByText('Renamed e2e', { exact: true })).toBeVisible();
	const renamed = page.locator('[data-slot="card"]').filter({ hasText: 'Renamed e2e' }).first();
	await renamed.getByRole('button', { name: 'Delete', exact: true }).click();
	await page.getByRole('alertdialog').getByRole('button', { name: 'Delete', exact: true }).click();
	await expect(page.getByText('Renamed e2e', { exact: true })).toHaveCount(0);
});

test('Add destination keeps its accessible name on a phone', async ({ page }) => {
	await signIn(page, 'boss');
	await page.setViewportSize({ width: 360, height: 800 });
	for (const path of ['/settings/notifications', '/settings/shared-destinations']) {
		await page.goto(path);
		await page.waitForLoadState('networkidle');
		await expect(page.getByRole('button', { name: 'Add destination', exact: true })).toBeVisible();
	}
});

test('a personal destination can switch on shared credentials', async ({ page }) => {
	await signIn(page, 'boss');
	const created = await page.request.post('/api/destinations', {
		data: {
			transport: 'ntfy', name: 'E2E shared ntfy', share_credentials: true,
			values: { url: 'https://ntfy.example', topic: 'shared-e2e', token: 'tk_shared' }
		}
	});
	expect(created.ok()).toBeTruthy();
	const sharedId = ((await created.json()) as { destination: { id: string } }).destination.id;
	try {
		await page.goto('/settings/notifications');
		await page.waitForLoadState('networkidle');
		await page.getByRole('button', { name: 'Add destination', exact: true }).click();
		const dialog = page.getByRole('dialog');
		await dialog.getByLabel('Transport').selectOption('ntfy');
		await dialog.getByLabel('Name').fill('E2E borrower');
		await dialog.getByRole('button', { name: 'Add', exact: true }).click();
		const card = page.locator('[data-slot="card"]').filter({ hasText: 'E2E borrower' }).first();
		const useShared = card.getByRole('switch', { name: 'Use configured ntfy' });
		await expect(useShared).toBeEnabled();
		await useShared.click();
		await expect(useShared).toBeChecked();
		await card.getByRole('button', { name: 'Delete', exact: true }).click();
		await page.getByRole('alertdialog').getByRole('button', { name: 'Delete', exact: true }).click();
		await expect(page.getByText('E2E borrower', { exact: true })).toHaveCount(0);
	} finally {
		await page.request.delete(`/api/destinations/${sharedId}`);
	}
});

test('removing a shared secret saves the clear', async ({ page }) => {
	await signIn(page, 'boss');
	const created = await page.request.post('/api/destinations', {
		data: {
			transport: 'ntfy', name: 'E2E remove secret', share_credentials: false,
			values: { url: 'https://ntfy.example', topic: 'secret-e2e', token: 'tk_keep' }
		}
	});
	expect(created.ok()).toBeTruthy();
	const id = ((await created.json()) as { destination: { id: string } }).destination.id;
	try {
		await page.goto('/settings/shared-destinations');
		await page.waitForLoadState('networkidle');
		const card = page.locator('[data-slot="card"]').filter({ hasText: 'E2E remove secret' }).first();
		await card.getByRole('button', { name: 'Remove', exact: true }).click();
		await card.getByRole('button', { name: 'Save', exact: true }).click();
		await expect(page.getByText('Saved', { exact: true })).toBeVisible();
		const listing = await (await page.request.get('/api/destinations')).json() as {
			destinations: { id: string; fields: { key: string; set: boolean }[] }[];
		};
		const dest = listing.destinations.find((d) => d.id === id);
		expect(dest?.fields.find((f) => f.key === 'token')?.set).toBe(false);
	} finally {
		await page.request.delete(`/api/destinations/${id}`);
	}
});

test.describe('Notifications and shared destinations edge cases', () => {
	test.use({ serviceWorkers: 'block' });

test('Shared destinations lists and saves plugin event switches', async ({ page }) => {
	await signIn(page, 'boss');
	let saved: Record<string, unknown> | null = null;
	await page.route('**/api/shared-notifications', async (route) => {
		if (route.request().method() === 'POST') {
			saved = route.request().postDataJSON();
			await route.fulfill({ json: { ok: true } });
			return;
		}
		const response = await route.fetch();
		const data = await response.json();
		data.plugin_notifications = [{
			id: 'example', name: 'Example', version: '1.0.0', state: 'started', consent: true,
			burst: 5, per_hour: 60, ceiling: 60, over_ceiling: false,
			templates: [{ id: 't', event: 'plugin.example.t', label: 'Example alert', description: 'A plugin event', priority: 'default', enabled: true }]
		}];
		await route.fulfill({ response, json: data });
	});
	await page.goto('/settings/shared-destinations');
	await page.waitForLoadState('networkidle');
	await page.getByRole('tab', { name: /^Shared events/ }).click();
	await page.getByRole('button', { name: 'Plugin events', exact: true }).click();
	const sw = page.getByRole('switch', { name: 'Example Example alert' });
	await expect(sw).toBeChecked();
	await sw.click();
	await expect.poll(() => saved).not.toBeNull();
	expect((saved as { events: Record<string, { enabled: boolean }> }).events['plugin.example.t']).toEqual({ enabled: false });
});

test('shared event parameters show a sticky unsaved bar with Discard and Save', async ({ page }) => {
	await signIn(page, 'boss');
	const before = (await (await page.request.get('/api/shared-notifications')).json()) as {
		events: Record<string, { enabled: boolean; layer?: number }>;
	};
	try {
		await page.goto('/settings/shared-destinations');
		await page.waitForLoadState('networkidle');
		await page.getByRole('tab', { name: /^Shared events/ }).click();
		const layer = page.getByLabel('Notify at layer');
		await layer.fill('9');
		await layer.press('Tab');
		const bar = page.getByRole('region', { name: 'Unsaved changes' });
		await expect(bar).toBeVisible();
		await bar.getByRole('button', { name: 'Discard', exact: true }).click();
		await expect(bar).toHaveCount(0);
		await expect(layer).toHaveValue(String(before.events.layer?.layer ?? 1));
		await layer.fill('7');
		await layer.press('Tab');
		await expect(bar).toBeVisible();
		await bar.getByRole('button', { name: 'Save', exact: true }).click();
		await expect(page.getByText('Shared events saved', { exact: true })).toBeVisible();
		await expect(bar).toHaveCount(0);
		const saved = (await (await page.request.get('/api/shared-notifications')).json()) as {
			events: Record<string, { layer?: number }>;
		};
		expect(saved.events.layer.layer).toBe(7);
	} finally {
		await page.request.post('/api/shared-notifications', { data: { events: before.events } });
	}
});

test('a failed plugin consent switch reverts and tells the user', async ({ page }) => {
	await signIn(page, 'boss');
	await page.route('**/api/my-notifications', async (route) => {
		if (route.request().method() !== 'GET') return route.continue();
		const response = await route.fetch();
		const data = await response.json();
		data.plugin_notifications = [{
			id: 'example', name: 'Example', version: '1.0.0', state: 'started', consent: true,
			burst: 5, per_hour: 60, ceiling: 60, over_ceiling: false, templates: []
		}];
		await route.fulfill({ response, json: data });
	});
	await page.route('**/api/plugins/*/notify', (route) =>
		route.request().method() === 'PATCH' ? route.fulfill({ status: 500, json: { error: 'nope' } }) : route.continue()
	);
	await page.goto('/settings/notifications');
	await page.waitForLoadState('networkidle');
	const sw = page.getByRole('switch', { name: 'Example notifications on' });
	await expect(sw).toBeChecked();
	await sw.click();
	await expect(page.getByText('nope', { exact: true })).toBeVisible();
	await expect(sw).toBeChecked();
	await expect(sw).not.toBeDisabled();
});

test('Notifications shows an error when its choices fail to load', async ({ page }) => {
	await signIn(page, 'boss');
	await page.route('**/api/my-notifications', (route) =>
		route.request().method() === 'GET'
			? route.fulfill({ status: 500, json: { error: 'nope' } })
			: route.continue()
	);
	await page.goto('/settings/notifications');
	await page.waitForLoadState('networkidle');
	await expect(page.getByText('Could not load your notification choices. Reload the page to try again.')).toBeVisible();
	await expect(page.getByRole('switch', { name: 'Print complete', exact: true })).toHaveCount(0);
	await expect(page.getByRole('button', { name: 'Save', exact: true })).toHaveCount(0);
});

test('Send push test calls /api/push-test for your own devices', async ({ page }) => {
	await page.addInitScript(() => {
		const sub = {
			endpoint: 'https://push.example/e2e',
			toJSON: () => ({ endpoint: 'https://push.example/e2e', keys: { p256dh: 'a', auth: 'b' } })
		};
		const reg = {
			pushManager: { getSubscription: async () => null, subscribe: async () => sub },
			ready: null, addEventListener() {}, removeEventListener() {}
		};
		Object.defineProperty(navigator, 'serviceWorker', {
			configurable: true,
			value: {
				getRegistration: async () => reg,
				register: async () => reg,
				ready: Promise.resolve(reg),
				addEventListener() {}, removeEventListener() {}
			}
		});
		(window as unknown as { PushManager: unknown }).PushManager = function PushManager() {};
		Object.defineProperty(window, 'Notification', {
			configurable: true,
			value: class {
				static permission = 'default';
				static requestPermission = async () => 'granted';
			}
		});
	});
	await signIn(page, 'boss');
	let tested = 0;
	await page.route('**/api/push-public-key', (route) => route.fulfill({ json: { publicKey: 'AAAA' } }));
	await page.route('**/api/push-subscribe', (route) => route.fulfill({ json: { ok: true } }));
	await page.route('**/api/push-test', (route) => {
		tested += 1;
		return route.fulfill({ json: { ok: true } });
	});
	await page.goto('/settings/notifications');
	await page.waitForLoadState('networkidle');
	await page.getByRole('button', { name: 'Send push test', exact: true }).click();
	await expect.poll(() => tested).toBe(1);
});

test('with login off, event changes on Notifications save the shared choices', async ({ page }) => {
	await signIn(page, 'boss');
	let sharedSaved: Record<string, unknown> | null = null;
	let myPosted = false;
	await page.route('**/api/me', async (route) => {
		const response = await route.fetch();
		const data = await response.json();
		data.user = '';
		await route.fulfill({ response, json: data });
	});
	await page.route('**/api/shared-notifications', async (route) => {
		sharedSaved = route.request().postDataJSON();
		await route.fulfill({ json: { ok: true } });
	});
	await page.route('**/api/my-notifications', (route) => {
		if (route.request().method() === 'POST') {
			myPosted = true;
			return route.fulfill({ status: 400, json: { error: 'Sign in with an account' } });
		}
		return route.continue();
	});
	await page.goto('/settings/notifications');
	await page.waitForLoadState('networkidle');
	const sw = page.getByRole('switch', { name: 'Print complete', exact: true });
	await sw.click();
	await expect.poll(() => sharedSaved).not.toBeNull();
	expect(myPosted).toBe(false);
	expect((sharedSaved as { events: Record<string, { enabled: boolean }> }).events.finished).toHaveProperty('enabled');
});

test('a personal card keeps its own server and sends only edited fields', async ({ page }) => {
	await signIn(page, 'boss');
	const shared = await page.request.post('/api/destinations', {
		data: {
			transport: 'ntfy', name: 'Own server shared', share_credentials: true,
			values: { url: 'https://shared.example', topic: 'shared-topic', token: 'tk_shared' }
		}
	});
	expect(shared.ok()).toBeTruthy();
	const sharedId = ((await shared.json()) as { destination: { id: string } }).destination.id;
	const mine = await page.request.post('/api/my-destinations', {
		data: {
			transport: 'ntfy', name: 'Own server e2e',
			values: { url: 'https://own.example', topic: 'own-topic', token: 'tk_own' }
		}
	});
	expect(mine.ok()).toBeTruthy();
	const personalId = ((await mine.json()) as { destination: { id: string } }).destination.id;
	expect((await page.request.patch(`/api/my-destinations/${personalId}`, {
		data: { use_shared_credentials: true }
	})).ok()).toBeTruthy();
	const bodies: Record<string, unknown>[] = [];
	page.on('request', (req) => {
		if (req.method() === 'PATCH' && req.url().includes('/api/my-destinations/')) bodies.push(req.postDataJSON());
	});
	try {
		await page.goto('/settings/notifications');
		await page.waitForLoadState('networkidle');
		const card = page.locator('[data-slot="card"]').filter({ hasText: 'Own server e2e' }).first();
		const useShared = card.getByRole('switch', { name: 'Use configured ntfy' });
		await expect(useShared).toBeChecked();
		await card.getByLabel('Your ntfy topic', { exact: true }).fill('edited-topic');
		await useShared.click();
		await expect(useShared).not.toBeChecked();
		await expect(card.getByLabel('ntfy server (blank = ntfy.sh)', { exact: true })).toHaveValue('https://own.example');
		await card.getByRole('button', { name: 'Save', exact: true }).click();
		await expect.poll(() => bodies.some((b) => (b.values as Record<string, unknown> | undefined)?.topic === 'edited-topic')).toBe(true);
		await expect.poll(async () => {
			const listing = await (await page.request.get('/api/my-destinations')).json() as {
				destinations: { id: string; fields: { key: string; value: unknown; set: boolean }[] }[];
			};
			const dest = listing.destinations.find((d) => d.id === personalId);
			return dest ? Object.fromEntries(dest.fields.map((f) => [f.key, f])) : null;
		}).toMatchObject({
			url: { value: 'https://own.example' },
			topic: { value: 'edited-topic' },
			token: { set: true }
		});
		const saveBody = bodies[bodies.length - 1];
		expect(saveBody.values).toEqual({ topic: 'edited-topic' });
	} finally {
		await page.request.delete(`/api/my-destinations/${personalId}`);
		await page.request.delete(`/api/destinations/${sharedId}`);
	}
});

test('a typed token stays unsaved while borrowing until borrowing is off', async ({ page }) => {
	await signIn(page, 'boss');
	const shared = await page.request.post('/api/destinations', {
		data: {
			transport: 'ntfy', name: 'Token shared', share_credentials: true,
			values: { url: 'https://shared.example', topic: 'shared-topic', token: 'tk_shared' }
		}
	});
	expect(shared.ok()).toBeTruthy();
	const sharedId = ((await shared.json()) as { destination: { id: string } }).destination.id;
	const mine = await page.request.post('/api/my-destinations', {
		data: { transport: 'ntfy', name: 'Token e2e', values: { url: 'https://own.example', topic: 'token-topic' } }
	});
	expect(mine.ok()).toBeTruthy();
	const personalId = ((await mine.json()) as { destination: { id: string } }).destination.id;
	const bodies: Record<string, unknown>[] = [];
	page.on('request', (req) => {
		if (req.method() === 'PATCH' && req.url().includes('/api/my-destinations/')) bodies.push(req.postDataJSON());
	});
	try {
		await page.goto('/settings/notifications');
		await page.waitForLoadState('networkidle');
		const card = page.locator('[data-slot="card"]').filter({ hasText: 'Token e2e' }).first();
		const token = card.getByLabel('Your ntfy access token (optional)', { exact: true });
		await token.fill('tk_typed');
		const useShared = card.getByRole('switch', { name: 'Use configured ntfy' });
		await useShared.click();
		await expect(useShared).toBeChecked();
		await card.getByRole('button', { name: 'Save', exact: true }).click();
		await expect.poll(() => bodies.some((b) => Array.isArray(b.clear) && b.values && Object.keys(b.values as object).length === 0)).toBe(true);
		expect(JSON.stringify(bodies)).not.toContain('tk_typed');
		await useShared.click();
		await expect(useShared).not.toBeChecked();
		await expect(card.getByLabel('Your ntfy access token (optional)', { exact: true })).toHaveValue('tk_typed');
		await card.getByRole('button', { name: 'Save', exact: true }).click();
		await expect.poll(() => bodies.some((b) => (b.values as Record<string, unknown> | undefined)?.token === 'tk_typed')).toBe(true);
		await expect.poll(async () => {
			const listing = await (await page.request.get('/api/my-destinations')).json() as {
				destinations: { id: string; fields: { key: string; set: boolean }[] }[];
			};
			const dest = listing.destinations.find((d) => d.id === personalId);
			return dest?.fields.find((f) => f.key === 'token')?.set;
		}).toBe(true);
	} finally {
		await page.request.delete(`/api/my-destinations/${personalId}`);
		await page.request.delete(`/api/destinations/${sharedId}`);
	}
});

test('saving events keeps unsaved edits on a destination card', async ({ page }) => {
	await signIn(page, 'boss');
	const mine = await page.request.post('/api/my-destinations', {
		data: { transport: 'ntfy', name: 'Events keep e2e', values: { url: 'https://ntfy.example', topic: 'original-topic' } }
	});
	expect(mine.ok()).toBeTruthy();
	const personalId = ((await mine.json()) as { destination: { id: string } }).destination.id;
	try {
		await page.goto('/settings/notifications');
		await page.waitForLoadState('networkidle');
		const card = page.locator('[data-slot="card"]').filter({ hasText: 'Events keep e2e' }).first();
		await card.getByLabel('Your ntfy topic', { exact: true }).fill('draft-topic');
		const posted = page.waitForRequest((req) => req.url().endsWith('/api/my-notifications') && req.method() === 'POST');
		await page.getByRole('switch', { name: 'Print complete', exact: true }).click();
		await posted;
		await expect(page.getByText('Events keep e2e', { exact: true })).toBeVisible();
		await expect(card.getByLabel('Your ntfy topic', { exact: true })).toHaveValue('draft-topic');
	} finally {
		await page.request.delete(`/api/my-destinations/${personalId}`);
	}
});

test('adding a shared destination keeps unsaved edits on other cards', async ({ page }) => {
	await signIn(page, 'boss');
	const existing = await page.request.post('/api/destinations', {
		data: { transport: 'ntfy', name: 'Shared keep e2e', values: { url: 'https://ntfy.example', topic: 'original-shared' } }
	});
	expect(existing.ok()).toBeTruthy();
	try {
		await page.goto('/settings/shared-destinations');
		await page.waitForLoadState('networkidle');
		const card = page.locator('[data-slot="card"]').filter({ hasText: 'Shared keep e2e' }).first();
		await card.getByLabel('ntfy topic', { exact: true }).fill('draft-shared');
		await page.getByRole('button', { name: 'Add destination', exact: true }).click();
		const dialog = page.getByRole('dialog');
		await dialog.getByLabel('Transport').selectOption('ntfy');
		await dialog.getByLabel('Name').fill('Added keep e2e');
		await dialog.getByRole('button', { name: 'Add', exact: true }).click();
		await expect(page.getByText('Added keep e2e', { exact: true })).toBeVisible();
		await expect(card.getByLabel('ntfy topic', { exact: true })).toHaveValue('draft-shared');
	} finally {
		const listing = await (await page.request.get('/api/destinations')).json() as { destinations: { id: string; name: string }[] };
		for (const d of listing.destinations) {
			if (d.name === 'Shared keep e2e' || d.name === 'Added keep e2e') await page.request.delete(`/api/destinations/${d.id}`);
		}
	}
});
});

test('Notifications hides an empty Devices section', async ({ page, browser }) => {
	await signIn(page, 'boss');
	await page.request.patch('/api/features', { data: { key: 'notify_webpush', enabled: false } });
	const emma = await (await browser.newContext()).newPage();
	try {
		await signIn(emma, 'emma');
		await emma.goto('/settings/notifications');
		await emma.waitForLoadState('networkidle');
		await expect(emma.getByRole('heading', { name: 'My destinations', exact: true })).toHaveCount(0);
		await expect(emma.getByText('No devices get push notifications for you yet.')).toHaveCount(0);
	} finally {
		await emma.context().close();
		await page.request.patch('/api/features', { data: { key: 'notify_webpush', enabled: true } }).catch(() => {});
	}
});

test('saving a connection clears and restores the missing-settings note', async ({ page }) => {
	await signIn(page, 'boss');
	await page.request.patch('/api/integrations', { data: { values: { 'mqtt.url': '' } } });
	try {
		await page.goto('/settings/mqtt');
		await page.waitForLoadState('networkidle');
		await expect(page.getByText('Needs settings on this page first.')).toBeVisible();
		await page.getByLabel('MQTT broker address').fill('mqtt://example.test:1883');
		await page.getByRole('button', { name: 'Save', exact: true }).click();
		await expect(page.getByText('Saved', { exact: true })).toBeVisible();
		await expect(page.getByText('Needs settings on this page first.')).toHaveCount(0);
		await page.getByLabel('MQTT broker address').fill('');
		await page.getByRole('button', { name: 'Save', exact: true }).click();
		await expect(page.getByText('Needs settings on this page first.')).toBeVisible();
	} finally {
		await page.request.patch('/api/integrations', { data: { values: { 'mqtt.url': '' } } }).catch(() => {});
	}
});

test('old Services and data links redirect to MQTT settings', async ({ page }) => {
	await signIn(page, 'boss');
	await page.goto('/settings/integrations');
	await expect(page).toHaveURL(/\/settings\/mqtt$/);
	await expect(page.getByRole('heading', { name: 'MQTT', exact: true })).toBeVisible();
});

test('risky modules and experimental printer types are marked', async ({ page }) => {
	await signIn(page, 'boss');
	await page.goto('/settings/printers');
	await page.waitForLoadState('networkidle');
	await expect(page.getByText('Advanced control', { exact: true }).locator('..')).toContainText('Risky');
	await page.getByRole('button', { name: 'Add printer', exact: true }).click();
	await page.getByRole('combobox', { name: 'Printer type' }).click();
	await expect(page.getByRole('option', { name: /Klipper – Moonraker HTTP API.*Experimental/ })).toBeVisible();
	await expect(page.getByRole('option', { name: /CC2.*Centauri Carbon 2/ })).not.toContainText('Experimental');
	await page.keyboard.press('Escape');
	await page.keyboard.press('Escape');
	await page.goto('/settings/slicer');
	await page.waitForLoadState('networkidle');
	await expect(page.getByText('Upload from slicer', { exact: true }).locator('..')).toContainText('Risky');
	await page.goto('/settings/api');
	await page.waitForLoadState('networkidle');
	await expect(page.getByText('Allow API access', { exact: true }).locator('..')).toContainText('Risky');
});

test('a risky feature asks before it is enabled', async ({ page }) => {
	await signIn(page, 'boss');
	const all = (await (await page.request.get('/api/features')).json()) as { key: string; enabled: boolean }[];
	const was = all.find((f) => f.key === 'advanced_control')?.enabled ?? true;
	await page.request.patch('/api/features', { data: { key: 'advanced_control', enabled: false } });
	try {
		await page.goto('/settings/printers');
		await page.waitForLoadState('networkidle');
		const sw = page.getByRole('switch', { name: 'Advanced control' });
		await expect(sw).not.toBeChecked();
		await sw.click();
		const confirm = page.getByRole('alertdialog');
		await expect(confirm.getByText('Advanced control is marked risky. Enable it?')).toBeVisible();
		await confirm.getByRole('button', { name: 'Cancel' }).click();
		await expect(confirm).toHaveCount(0);
		await expect(sw).not.toBeChecked();
	} finally {
		await page.request.patch('/api/features', { data: { key: 'advanced_control', enabled: was } }).catch(() => {});
	}
});

test('the Server page holds the env settings, update notice and setup helper', async ({ page }) => {
	await signIn(page, 'boss');
	await page.goto('/settings/server');
	await page.waitForLoadState('networkidle');
	await expect(page.getByRole('heading', { name: 'Server', exact: true })).toBeVisible();
	await expect(page.getByRole('heading', { name: 'Environment (.env)' })).toBeVisible();
	await expect(page.getByRole('switch', { name: 'New version notice', exact: true })).toBeVisible();
	await expect(page.getByRole('button', { name: 'Run setup again' })).toBeVisible();
	await page.goto('/settings/features');
	await expect(page.getByRole('button', { name: 'Run setup again' })).toHaveCount(0);
});

test.describe('settings pages that call the API', () => {
	test.use({ serviceWorkers: 'block' });

	// Until the features arrive everything counts as on, and the permissions can come first.
	test('with print requests off, no page asks for them before the features arrive', async ({ page }) => {
		await signIn(page, 'boss');
		await page.request.patch('/api/features', { data: { key: 'print_requests', enabled: false } });
		const asked: string[] = [];
		page.on('request', (r) => new URL(r.url()).pathname === '/api/requests' && asked.push(page.url()));
		await page.route('**/api/features', async (route) => {
			await new Promise((done) => setTimeout(done, 700));
			await route.continue();
		});
		try {
			for (const path of ['/settings/slicer', '/queue']) {
				await page.goto(path);
				await page.waitForLoadState('networkidle');
			}
			expect(asked).toEqual([]);
		} finally {
			await page.unrouteAll({ behavior: 'ignoreErrors' });
			await page.request.patch('/api/features', { data: { key: 'print_requests', enabled: true } }).catch(() => {});
		}
	});

	test('a failed feature save says why', async ({ page }) => {
		await signIn(page, 'boss');
		await page.goto('/settings/server');
		await page.waitForLoadState('networkidle');
		await page.route('**/api/features', (route) =>
			route.request().method() === 'PATCH'
				? route.fulfill({ status: 500, json: { error: 'That switch could not be saved' } })
				: route.continue()
		);
		const sw = page.getByRole('switch', { name: 'New version notice' });
		const before = await sw.isChecked();
		await sw.click();
		await expect(page.getByText('That switch could not be saved')).toBeVisible();
		await expect(sw).toBeChecked({ checked: before });
	});

	test('the login-off warning shows once on Camera & monitoring', async ({ page }) => {
		await signIn(page, 'boss');
		await page.route('**/api/security-status', (route) => route.fulfill({ json: { auth_enabled: false } }));
		await page.goto('/settings/camera');
		await page.waitForLoadState('networkidle');
		await expect(page.getByText(/Login is switched off/)).toHaveCount(1);
	});

	test('integration fields show where a value comes from', async ({ page }) => {
		await signIn(page, 'boss');
		await page.route('**/api/integrations', async (route) => {
			const response = await route.fetch();
			const data = await response.json();
			const field = data.fields.find((f: { key: string }) => f.key === 'mqtt.url');
			if (field) field.source = 'env';
			await route.fulfill({ response, json: data });
		});
		await page.goto('/settings/mqtt');
		await page.waitForLoadState('networkidle');
		await expect(page.getByText('From .env', { exact: true })).toBeVisible();
	});

	test('Server says when environment settings cannot load', async ({ page }) => {
		await signIn(page, 'boss');
		await page.route('**/api/integrations', (route) => route.fulfill({ status: 500, json: { error: 'nope' } }));
		await page.goto('/settings/server');
		await expect(page.getByText('Could not load server settings.')).toBeVisible();
	});
});

test('a feature-off settings page lets an admin switch it back on', async ({ page }) => {
	await signIn(page, 'boss');
	await page.request.patch('/api/features', { data: { key: 'notifications', enabled: false } });
	try {
		await page.goto('/settings/notifications');
		await expect(page.getByRole('heading', { name: 'This feature is turned off', exact: true })).toBeVisible();
		const sw = page.getByRole('switch', { name: 'Notifications', exact: true }).first();
		await expect(sw).not.toBeChecked();
		await sw.click();
		await expect(page.getByRole('heading', { name: 'Notifications', exact: true })).toBeVisible();
		await expect(page.getByRole('switch', { name: 'Notifications', exact: true }).first()).toBeChecked();
	} finally {
		await page.request.patch('/api/features', { data: { key: 'notifications', enabled: true } }).catch(() => {});
	}
});

test('changing your password requires the current password', async ({ page }) => {
	await signIn(page, 'boss');
	const faults = watch(page);
	await page.goto('/settings/account');
	await page.getByLabel('Current password', { exact: true }).fill('wrong-password');
	await page.getByLabel('New password', { exact: true }).fill('newsecret1');
	await page.getByLabel('Confirm new password', { exact: true }).fill('newsecret1');
	await page.getByRole('button', { name: 'Change password' }).click();
	await expect(page.getByText('Current password is incorrect')).toBeVisible();
	await page.goto('/settings/account');
	await expect(page.getByRole('heading', { name: 'Account', exact: true })).toBeVisible();
	expect(faults.filter((f) => !/400 \/api\/change-password|status of 400/.test(f))).toEqual([]);
});

test("a request someone makes shows up in the Inbox count on the Printers page", async ({ page, browser }) => {
	await signIn(page, 'boss');
	await page.goto('/');
	const inbox = page.getByRole('list', { name: 'Summary' });
	await expect(inbox).toContainText('0 in inbox');
	const emma = await (await browser.newContext()).newPage();
	await signIn(emma, 'emma');
	const r = await emma.request.post('/api/requests', { data: { title: 'Garmin mount', url: 'https://example.com/model', quantity: 1 } });
	expect(r.ok()).toBeTruthy();
	await page.reload();
	await expect(inbox).toContainText('1 in inbox');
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
	test.use({ serviceWorkers: 'block' });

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

	test('in Add printer with an experimental type', async ({ page }) => {
		await signIn(page, 'boss');
		await page.goto('/settings/printers');
		await page.waitForLoadState('networkidle');
		await page.getByRole('button', { name: 'Add printer', exact: true }).click();
		await page.getByRole('combobox', { name: 'Printer type' }).click();
		const option = page.getByRole('option', { name: /Klipper – Moonraker HTTP API.*Experimental/ });
		await expect(option).toBeVisible();
		const box = (await option.boundingBox())!;
		expect(box.x).toBeGreaterThanOrEqual(0);
		expect(box.x + box.width).toBeLessThanOrEqual(360);
	});

	test('on Shared destinations, both tabs fit and read in dark mode', async ({ page }) => {
		await page.emulateMedia({ colorScheme: 'dark' });
		await signIn(page, 'boss');
		await page.goto('/settings/shared-destinations?tab=events');
		await page.waitForLoadState('networkidle');
		await expect(page.getByRole('tab', { name: /^Shared events/ })).toBeVisible();
		await expect(page.getByText('These events go to every shared destination.', { exact: false })).toBeVisible();
		expect(await cutOff(page), 'Shared events').toEqual([]);
		await page.getByRole('tab', { name: /^Destinations/ }).click();
		await expect(page.getByRole('button', { name: 'Add destination', exact: true })).toBeVisible();
		expect(await cutOff(page), 'Destinations').toEqual([]);
	});

	test('on the integration pages, Optional modules and Server', async ({ page }) => {
		await signIn(page, 'boss');
		for (const path of ['/settings/mqtt', '/settings/spoolman', '/settings/slicer', '/settings/camera', '/settings/notifications', '/settings/shared-destinations', '/settings/features', '/settings/server']) {
			await page.goto(path);
			await page.waitForLoadState('networkidle');
			for (const group of await page.locator('main details').all()) await group.evaluate((d: HTMLDetailsElement) => (d.open = true));
			expect(await cutOff(page), path).toEqual([]);
		}
	});

	test('on Plugins, API access and Forensics in dark mode', async ({ page }) => {
		await page.emulateMedia({ colorScheme: 'dark' });
		await signIn(page, 'boss');
		for (const path of ['/settings/plugins', '/settings/api', '/settings/forensics']) {
			await page.goto(path);
			await page.waitForLoadState('networkidle');
			expect(await cutOff(page), path).toEqual([]);
		}
		await page.locator('main details summary').filter({ hasText: 'Advanced diagnostics' }).click();
		expect(await cutOff(page), 'Forensics advanced').toEqual([]);
		expect(await cutOff(page)).toEqual([]);
	});

	test('in dark mode with an integration advanced section open', async ({ page }) => {
		await page.emulateMedia({ colorScheme: 'dark' });
		await signIn(page, 'boss');
		await page.goto('/settings/mqtt');
		await page.waitForLoadState('networkidle');
		await expect(page.getByLabel('MQTT broker address', { exact: true })).toBeVisible();
		await page.getByText('Show advanced', { exact: true }).click();
		await expect(page.getByLabel('TLS CA bundle file (optional, mqtts:// only)', { exact: true })).toBeVisible();
		expect(await cutOff(page)).toEqual([]);
	});

	test('in dark mode with notification presets open', async ({ page }) => {
		await page.emulateMedia({ colorScheme: 'dark' });
		await signIn(page, 'boss');
		await page.goto('/settings/notifications');
		await page.waitForLoadState('networkidle');
		await page.getByRole('button', { name: 'Preview events', exact: true }).click();
		await expect(page.getByRole('button', { name: 'Important only', exact: true })).toBeVisible();
		await page.getByRole('button', { name: 'Problems', exact: true }).click();
		await expect(page.getByRole('switch', { name: 'Print error', exact: true })).toBeVisible();
		expect(await cutOff(page)).toEqual([]);
	});

	test('in Report a bug and Add part', async ({ page }) => {
		await signIn(page, 'boss');
		await page.goto('/');
		await page.getByRole('button', { name: 'Report bug' }).click();
		const dialog = page.getByRole('dialog');
		await expect(dialog.getByLabel(/^Diagnostics/)).toHaveValue(/Spooler version/);
		expect(await cutOff(page)).toEqual([]);
		expect(await dialog.evaluate((d) => d.scrollWidth - d.clientWidth), 'scrolls sideways').toBeLessThanOrEqual(0);
		await page.goto('/service');
		await page.getByRole('link', { name: /Mock CC1/ }).first().click();
		await page.getByRole('button', { name: 'Add part' }).first().click();
		await expect(dialog).toBeVisible();
		expect(await cutOff(page)).toEqual([]);
	});

	test('in a question about something with a long name', async ({ page }) => {
		await signIn(page, 'boss');
		await page.route('**/api/users', async (route) => {
			const res = await route.fetch();
			await route.fulfill({ response: res, body: (await res.text()).replaceAll('emma', 'a_long_name_'.repeat(5)) });
		});
		await page.goto('/settings/users');
		await page.getByRole('button', { name: 'Delete', exact: true }).last().click();
		const question = page.getByRole('alertdialog');
		await expect(question).toContainText('a_long_name_');
		expect(await question.evaluate((d) => d.scrollWidth - d.clientWidth)).toBeLessThanOrEqual(0);
	});

	test('on Notifications event rows, the text keeps its width', async ({ page }) => {
		await signIn(page, 'boss');
		await page.goto('/settings/notifications');
		await page.waitForLoadState('networkidle');
		await page.getByRole('button', { name: 'Preview events', exact: true }).click();
		await page.getByRole('button', { name: 'Problems', exact: true }).click();
		const desc = page.getByText('When a printer has been unreachable for a while, and when it comes back');
		for (const width of [360, 390, 430]) {
			await page.setViewportSize({ width, height: 800 });
			const box = await desc.evaluate((el) => el.getBoundingClientRect().width);
			expect(box, `${width} px`).toBeGreaterThan(200);
		}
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
	for (const path of ['/settings/mqtt', '/settings/spoolman', '/settings/slicer', '/settings/camera', '/settings/notifications', '/settings/shared-destinations', '/settings/features', '/settings/server', '/settings/printers', '/settings/buttons', '/settings/backup']) {
		await page.goto(path);
		await page.waitForLoadState('networkidle');
		for (const group of await page.locator('main details').all()) await group.evaluate((d: HTMLDetailsElement) => (d.open = true));
		await expect(page.getByRole('switch').first()).toBeVisible();
		await expect(page.getByRole('switch', { name: /^$/ }), path).toHaveCount(0);
	}
});

test.describe('the printer card', () => {
	const events = [
		{ kind: 'pause', layer: 79, z: '16.0', pct: 67 },
		{ kind: 'filament_change', layer: 99, z: '20.0', pct: 83, tool: 1, color: '#e06a2b', material: 'PETG' }
	];
	const print = { filename: 'a-really-long-file-name-for-the-shelf-bracket_0.2mm_PLA_2h30m.gcode', progress: 42, layer: 51, total_layer: 120, time_elapsed: 2460, time_remaining: 3360, gcode_events: events, nozzle_temp: 220, nozzle_target: 220 };
	const states = [
		{ state: 'idle' },
		{ ...print, state: 'printing' },
		{ ...print, state: 'paused', state_reason: { kind: 'pause', initiated_by: 'printer', message: 'Filament ran out', code: 1 } },
		{ ...print, state: 'error', state_reason: { kind: 'error', initiated_by: 'printer', message: 'Nozzle clog detected', code: 103 } }
	];

	for (const width of [360, 1500]) {
		test(`keeps every control in its place from idle to error at ${width} px`, async ({ page }) => {
			await page.setViewportSize({ width, height: 900 });
			const show = await dress(page, 'mock-cc1');
			await signIn(page, 'boss');
			await page.goto('/');
			const card = page.locator('[data-slot="card"]').filter({ hasText: 'Mock CC1' });
			const places: Record<string, unknown> = {};
			for (const s of states) {
				await show(s);
				await expect(card.getByText(new RegExp(`^${s.state}\\b`, 'i')).filter({ visible: true }).first()).toBeVisible();
				const top = (await card.boundingBox())!;
				const at = async (name: RegExp) => {
					const b = (await card.getByRole('button', { name }).boundingBox())!;
					return [Math.round(b.x - top.x), Math.round(b.y - top.y)];
				};
				places[s.state] = [await at(/^Light o/), await at(/^Advanced control$/)];
				expect(await cutOff(page), s.state).toEqual([]);
				// The picture stays in its own column, clear of the spools beside it.
				const picture = card.locator('.picture');
				expect(await picture.evaluate((el) => el.getBoundingClientRect().right <= el.parentElement!.getBoundingClientRect().right + 1), `${s.state}: picture`).toBe(true);
			}
			expect(places).toEqual(Object.fromEntries(states.map((s) => [s.state, places.idle])));
		});
	}

	test('cycles the time readout between finish time, elapsed and time left', async ({ page }) => {
		const show = await dress(page, 'mock-cc1');
		await signIn(page, 'boss');
		await page.goto('/');
		await show({ ...print, state: 'printing', time_remaining: 3360 });
		const time = page.getByRole('button', { name: /Print time display/ });
		await expect(time).toHaveText(/^Done /);
		await time.click();
		await expect(time).toHaveText('41m elapsed');
		await time.click();
		await expect(time).toHaveText('56m left');
		await time.click();
		await expect(time).toHaveText(/^Done /);
		await time.click();
		await expect(time).toHaveText('41m elapsed');
		await page.reload();
		await expect(page.getByRole('button', { name: /Print time display/ })).toHaveText('41m elapsed');
	});

	test('sends the speed that was picked, and nothing for the one it already has', async ({ page }) => {
		const sent: { action?: string; speed?: number }[] = [];
		const show = await dress(page, 'mock-cc1', (m) => sent.push(m));
		await signIn(page, 'boss');
		await page.goto('/');
		await show({ ...print, state: 'printing', speed_factor: 100 });
		const speed = page.getByLabel('Print speed');
		await expect(speed).toHaveText('100%');
		await speed.click();
		await page.getByRole('option', { name: 'Balanced 100%' }).click();
		await speed.click();
		await page.getByRole('option', { name: 'Sport 130%' }).click();
		await expect.poll(() => sent.filter((m) => JSON.stringify(m).includes('speed')).length).toBe(1);
		expect(JSON.stringify(sent)).toContain('130');
	});
});

test('at 360 px More opens the pages the tab bar has no room for', async ({ page }) => {
	await page.setViewportSize({ width: 360, height: 800 });
	await signIn(page, 'boss');
	await page.goto('/');
	const bar = page.getByRole('navigation', { name: 'Main' });
	await expect(bar.getByRole('link')).toHaveCount(4);
	await bar.getByRole('button', { name: /More/ }).click();
	await page.getByRole('dialog').getByRole('link', { name: 'Settings', exact: true }).click();
	await expect(page).toHaveURL(/\/settings$/);
	await expect(page.getByRole('dialog')).toHaveCount(0);
});

test('closing a button card keeps unsaved edits', async ({ page }) => {
	await signIn(page, 'boss');
	const faults = watch(page);
	await page.goto('/settings/buttons');
	await page.getByRole('button', { name: 'Add button' }).click();
	const adding = page.locator('[data-slot="card"]').filter({ hasText: 'New button' });
	await adding.getByPlaceholder('Power printer').fill('E2E button');
	await adding.getByPlaceholder('https://home.example/api/webhook/…').fill('https://example.com/hook');
	await adding.getByRole('button', { name: 'Save', exact: true }).click();

	const card = page.locator('[data-slot="card"]').filter({ hasText: 'E2E button' });
	await expect(card).toBeVisible();
	await expect(card).toContainText('any time · global');
	const toggle = card.locator('button[aria-expanded]');
	await expect(toggle).toHaveAttribute('aria-expanded', 'true');
	const labelInput = card.getByPlaceholder('Power printer');
	await labelInput.fill('Unsaved label');
	await toggle.click();
	await expect(toggle).toHaveAttribute('aria-expanded', 'false');
	await expect(labelInput).toBeHidden();
	await toggle.click();
	await expect(labelInput).toHaveValue('Unsaved label');

	await card.getByRole('button', { name: 'Delete' }).click();
	await page.getByRole('alertdialog').getByRole('button', { name: 'Delete', exact: true }).click();
	await expect(card).toHaveCount(0);
	expect(faults).toEqual([]);
});

test('a custom power button warns about a hot nozzle before sending', async ({ page }) => {
	await signIn(page, 'boss');
	await page.goto('/settings/buttons');
	await page.getByRole('button', { name: 'Add button' }).click();
	const adding = page.locator('[data-slot="card"]').filter({ hasText: 'New button' });
	await adding.getByPlaceholder('Power printer').fill('Hot power');
	await adding.locator('select').nth(0).selectOption('power');
	await adding.getByPlaceholder('https://home.example/api/webhook/…').fill('http://127.0.0.1:8090/api/health');
	await adding.locator('select').nth(2).selectOption('GET');
	await adding.locator('select').nth(3).selectOption('mock-cc1');
	await adding.getByRole('button', { name: 'Save', exact: true }).click();
	await expect(page.locator('[data-slot="card"]').filter({ hasText: 'Hot power' })).toBeVisible();
	try {
		const show = await dress(page, 'mock-cc1');
		await page.goto('/');
		const now = Math.floor(Date.now() / 1000);
		await show({
			state: 'idle',
			connected: true,
			filename: '',
			nozzle_temp: 112,
			last_seen: now,
			server_time: now
		});
		const card = page.locator('[data-slot="card"]').filter({ hasText: 'Mock CC1' }).first();
		const power = card.getByRole('button', { name: /^Hot power:/ });
		await expect(power).toBeVisible();
		await power.click();
		const dialog = page.getByRole('alertdialog');
		await expect(dialog.getByRole('heading', { name: 'Power off Mock CC1 while the nozzle is hot?' })).toBeVisible();
		await expect(dialog).toContainText('112 °C');
		await expect(dialog).toContainText('50 °C');
		await dialog.getByRole('button', { name: 'Wait for cooling' }).click();
		await expect(dialog).toHaveCount(0);

		await power.click();
		await page.getByRole('alertdialog').getByRole('button', { name: 'Power off anyway' }).click();
		await expect(page.getByText('Hot power: turned off')).toBeVisible();
	} finally {
		await page.goto('/settings/buttons');
		const card = page.locator('[data-slot="card"]').filter({ hasText: 'Hot power' });
		await card.locator('button[aria-expanded]').click();
		await card.getByRole('button', { name: 'Delete' }).click();
		await page.getByRole('alertdialog').getByRole('button', { name: 'Delete', exact: true }).click();
	}
});

test('skipping auto-off for a print shows on the power button and can be undone', async ({ page }) => {
	// The mock has no smart plug: give its CC1 a print and a power button, and answer as the server does.
	const sent: Record<string, unknown>[] = [];
	const plug = { id: 'plug', label: 'Plug', kind: 'power', vendor: 'home_assistant', placement: 'mock-cc1', state: 'on', auto_off: true, auto_off_delay_min: 5, auto_off_mode: 'always' };
	await page.routeWebSocket(/\/ws$/, (ws) => {
		const server = ws.connectToServer();
		ws.onMessage((m) => {
			const msg = JSON.parse(String(m));
			if (msg.action !== 'skip_auto_off') return server.send(m);
			sent.push(msg);
			ws.send(JSON.stringify({ type: 'button_state', button_id: 'plug', auto_off_skipped: msg.skip }));
		});
		server.onMessage((m) => {
			const msg = JSON.parse(String(m));
			if (msg.type === 'buttons') msg.buttons = [plug];
			for (const p of [msg.printer, ...(msg.printers ?? [])]) if (p?.id === 'mock-cc1') Object.assign(p, { state: 'printing', connected: true });
			ws.send(JSON.stringify(msg));
		});
	});
	await signIn(page, 'boss');
	await page.setViewportSize({ width: 360, height: 800 });
	await page.goto('/');
	const power = page.getByRole('button', { name: /^Plug:/ });
	await expect(power).toHaveAccessibleName(/switches off 5 min after the nozzle cools/);
	await power.click();
	await page.getByRole('menuitem', { name: /Skip auto-off after this print/ }).click();
	await expect(power).toHaveAccessibleName(/auto-off is skipped for this print/);

	await power.click();
	const menu = page.getByRole('menu');
	await expect(menu).toContainText('Auto-off skipped for this print');
	await expect(menu.getByRole('menuitem', { name: /Skip auto-off after this print/ })).toHaveCount(0);
	await menu.getByRole('menuitem', { name: /Undo skip/ }).click();
	await expect(power).toHaveAccessibleName(/switches off 5 min after the nozzle cools/);
	expect(sent.map((m) => m.skip)).toEqual([true, false]);
});

// The service worker is blocked so page.route can answer /api/me.
test.describe('the Me page on a phone', () => {
	test.use({ serviceWorkers: 'block', viewport: { width: 360, height: 800 } });

	test('keeps long file names inside their cards', async ({ page }) => {
		await signIn(page, 'boss');
		const me = await (await page.request.get('/api/me')).json();
		const file = `${'a_long_file_name_'.repeat(5)}.gcode`;
		me.stats = { ...me.stats, prints: 2, longest_s: 7200, longest_file: file, biggest_g: 120, biggest_file: file };
		me.jobs = [{ id: 'j1', filename: file, status: 'queued', printer: 'Bench' }];
		await page.route('**/api/me', (route) => route.fulfill({ json: me }));
		await page.goto('/me');
		await expect(page.getByText('My jobs in the queue')).toBeVisible();
		const tooWide = await page
			.locator('main [data-slot="card"]')
			.evaluateAll((cards) => cards.filter((c) => c.scrollWidth > c.clientWidth).map((c) => c.querySelector('[data-slot="card-title"]')?.textContent));
		expect(tooWide).toEqual([]);
	});
});
