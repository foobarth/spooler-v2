import { test, expect, type Page } from '@playwright/test';
import { PASSWORD, signIn, watch } from './helpers';

// By the printer's name, not the card's title: during a print the title is the file's name.
const printerCard = (page: Page, name: string) =>
	page.locator('[data-slot="card"]').filter({ has: page.getByTitle(name, { exact: true }) });

const jobCard = (page: Page, filename: string) =>
	page.locator('[data-slot="card"][data-job]').filter({ hasText: filename });

const asJson = async <T>(response: { json: () => Promise<unknown> }) => (await response.json()) as T;

test('signing in with a wrong password shows an error; a protected page returns after sign-in', async ({ page }) => {
	await page.goto('/queue');
	await expect(page).toHaveURL(/\/login\?next=/);
	expect(new URL(page.url()).searchParams.get('next')).toBe('/queue');

	await page.getByLabel(/user/i).fill('boss');
	await page.getByLabel(/password/i).first().fill('wrong-password');
	await page.getByRole('button', { name: /sign in/i }).click();
	await expect(page.getByRole('alert')).toHaveText('Wrong username or password.');
	await expect(page).toHaveURL(/\/login\?next=/);
	await expect(page.getByRole('status')).toHaveCount(0);

	const faults = watch(page);
	await page.getByLabel(/password/i).first().fill(PASSWORD);
	await page.getByRole('button', { name: /sign in/i }).click();
	await expect(page).toHaveURL(/\/queue$/);
	await expect(page.getByRole('heading', { name: 'Queue', exact: true })).toBeVisible();
	await page.waitForLoadState('networkidle');
	expect(faults).toEqual([]);
});

test('a stale session cookie sends you to sign in with the reason and back to the page', async ({ page, context }) => {
	await page.goto('/login');
	const origin = new URL(page.url()).origin;
	await context.addCookies([{ name: 'spooler_sid', value: 'stale-session-cookie', url: origin }]);
	await page.goto('/queue');
	await expect(page).toHaveURL(/\/login\?next=(%2F|\/)queue&reason=session_invalid/);
	await expect(page.getByRole('status')).toContainText('Your session is no longer valid. Spooler may have restarted; sign in again.');
	await page.getByLabel(/user/i).fill('boss');
	await page.getByLabel(/password/i).first().fill(PASSWORD);
	await page.getByRole('button', { name: /sign in/i }).click();
	await expect(page).toHaveURL(/\/queue$/);
	await expect(page.getByRole('heading', { name: 'Queue', exact: true })).toBeVisible();
});

test('opening sign in directly with an unknown cookie does not guess a reason', async ({ page, context }) => {
	await page.goto('/login');
	const origin = new URL(page.url()).origin;
	await context.addCookies([{ name: 'spooler_sid', value: 'unknown-cookie', url: origin }]);
	await page.goto('/login');
	await expect(page.getByRole('heading', { name: 'Sign in', exact: true })).toBeVisible();
	await expect(page.getByRole('status')).toHaveCount(0);
});

test('an upload that gets 401 sends you to sign in with the reason', async ({ page, browser }) => {
	await signIn(page, 'boss');
	await page.goto('/queue');
	await expect(page.getByRole('heading', { name: 'Queue', exact: true })).toBeVisible();
	const other = await browser.newContext();
	const otherPage = await other.newPage();
	try {
		await signIn(otherPage, 'boss');
		expect((await otherPage.request.post('/api/me/sign-out-others')).ok()).toBeTruthy();
		await page.getByRole('button', { name: /Add to queue/ }).click();
		await page.locator('input[type=file]').setInputFiles({ name: 'expired.gcode', mimeType: 'text/plain', buffer: Buffer.from('; test\nG1 X0 Y0\n') });
		await expect(page).toHaveURL(/\/login\?next=(%2F|\/)queue&reason=signed_out_elsewhere/);
		await expect(page.getByRole('status')).toContainText('You were signed out somewhere else. Sign in again to continue.');
	} finally {
		await other.close();
	}
});

test('a session ended elsewhere sends any page to sign in with the reason', async ({ page, browser }) => {
	await signIn(page, 'boss');
	await page.goto('/');
	await expect(page.getByRole('heading', { name: 'Printers', exact: true })).toBeVisible();
	const other = await browser.newContext();
	const otherPage = await other.newPage();
	try {
		await signIn(otherPage, 'boss');
		const r = await otherPage.request.post('/api/me/sign-out-others');
		expect(r.ok()).toBeTruthy();
		// The first page is still open; its next API call gets 401 and leaves the page.
		await page.evaluate(() => fetch('/api/queue').catch(() => null));
		await expect(page).toHaveURL(/\/login\?next=(%2F|\/)&reason=signed_out_elsewhere/);
		await expect(page.getByRole('status')).toContainText('You were signed out somewhere else. Sign in again to continue.');
	} finally {
		await other.close();
	}
});

test('a signed-in user can sign out and is sent back to sign in', async ({ page }) => {
	await signIn(page, 'boss');
	const faults = watch(page);
	await page.goto('/');
	await expect(page.getByRole('heading', { name: 'Printers', exact: true })).toBeVisible();

	await page.getByRole('button', { name: 'Account' }).click();
	await expect(page.getByRole('menuitem', { name: 'Sign out' })).toBeVisible();
	await page.getByRole('menuitem', { name: 'Sign out' }).click();
	await expect(page).toHaveURL(/\/login$/);
	await expect(page.getByRole('heading', { name: 'Sign in', exact: true })).toBeVisible();

	// The signed-out sign-in page asks /api/me and expects 401; that refusal is not a fault.
	expect(faults.filter((f) => !/401 \/api\/me|status of 401/.test(f))).toEqual([]);
});

test('printer cards show both mock printers; light and advanced control work on the CC1', async ({ page }) => {
	await signIn(page, 'boss');
	const faults = watch(page);
	await page.goto('/');
	await expect(page.getByRole('heading', { name: 'Printers', exact: true })).toBeVisible();

	const cc1 = printerCard(page, 'Mock CC1');
	const cc2 = printerCard(page, 'Mock CC2');
	await expect(cc1).toBeVisible();
	await expect(cc2).toBeVisible();
	// The CC1 speaks SDCP over the mock WebSocket; its live state arrives as Idle.
	await expect(cc1.getByText('Idle', { exact: true }).filter({ visible: true })).toBeVisible({ timeout: 10_000 });
	await expect(cc1.getByText('Offline', { exact: true })).toHaveCount(0);
	// The CC2 is skipped (and shows Offline) when a local broker holds port 1883.
	await expect(cc2.locator('[data-slot="card-title"]').filter({ visible: true })).toHaveText('Mock CC2');

	const light = cc1.getByRole('button', { name: /^Light (on|off)$/ });
	await expect(light).toBeEnabled();
	await expect(light).toHaveAttribute('aria-pressed', 'false');
	await light.click();
	await expect(cc1.getByRole('button', { name: 'Light on' })).toHaveAttribute('aria-pressed', 'true');
	await cc1.getByRole('button', { name: 'Light on' }).click();
	await expect(cc1.getByRole('button', { name: 'Light off' })).toHaveAttribute('aria-pressed', 'false');

	const advanced = cc1.getByRole('button', { name: 'Advanced control' });
	await expect(advanced).toBeEnabled();
	await advanced.click();
	const dialog = page.getByRole('dialog');
	await expect(dialog.getByRole('heading', { name: 'Advanced control' })).toBeVisible();
	await dialog.getByRole('button', { name: 'Cancel' }).click();
	await expect(dialog).toHaveCount(0);

	await advanced.click();
	await dialog.getByRole('button', { name: 'Continue' }).click();
	await expect(dialog.getByRole('tab', { name: 'Heat' })).toBeVisible();
	await expect(dialog.getByText('Nozzle', { exact: true }).first()).toBeVisible();
	await dialog.getByRole('button', { name: 'Close' }).click();
	await expect(dialog).toHaveCount(0);

	expect(faults).toEqual([]);
});

test('queue: add a file tied to the CC1, edit its details, open the start dialog, and switch views', async ({ page }) => {
	await signIn(page, 'boss');
	const faults = watch(page);
	const filename = 'e2e-queue-flow.gcode';
	const gcode = [
		'; total layer number: 10',
		'; layer_height = 0.2',
		'; filament used [g] = 1.2',
		'; filament used [mm] = 40.0',
		'; estimated printing time (normal mode) = 2m 30s',
		'; filament_type = PLA',
		'; printer_model = Centauri Carbon',
		'G1 X0 Y0',
		''
	].join('\n');

	const cleanup = async () => {
		const r = await page.request.get('/api/queue').catch(() => null);
		if (!r?.ok()) return;
		const { jobs } = await asJson<{ jobs: { id: string; filename?: string }[] }>(r);
		for (const j of jobs) if (j.filename === filename) await page.request.delete(`/api/queue/${j.id}`).catch(() => {});
	};

	try {
		await page.goto('/queue');
		await expect(page.getByRole('heading', { name: 'Queue', exact: true })).toBeVisible();
		await page.getByRole('button', { name: /Add to queue/ }).click();
		// Tied here: a free printer takes the job at once, and Details only offers Printer while it waits.
		await page.getByRole('combobox', { name: 'Specific printer' }).click();
		await page.getByRole('option', { name: 'Mock CC1' }).click();
		await page.locator('input[type=file]').setInputFiles({ name: filename, mimeType: 'text/plain', buffer: Buffer.from(gcode) });

		const card = jobCard(page, filename);
		await expect(card).toBeVisible();
		await expect(card.getByText('3m')).toBeVisible();

		await card.getByRole('button', { name: 'Details' }).click();
		await card.getByLabel('Project').fill('E2E Project');
		await card.getByLabel('Reference no.').fill('E2E-42');
		await card.getByLabel('Note').fill('Queue flow note');
		await card.getByRole('button', { name: 'Save', exact: true }).click();

		await expect(card.getByText('E2E Project', { exact: true })).toBeVisible();
		await expect(card.getByText('#E2E-42')).toBeVisible();
		await expect(card.getByText('Queue flow note')).toBeVisible();
		await expect(card.getByText('Ready on Mock CC1')).toBeVisible();

		await page.reload();
		const reloaded = jobCard(page, filename);
		await expect(reloaded.getByText('E2E Project', { exact: true })).toBeVisible();
		await expect(reloaded.getByText('#E2E-42')).toBeVisible();
		await expect(reloaded.getByText('Queue flow note')).toBeVisible();
		await expect(reloaded.getByText('Ready on Mock CC1')).toBeVisible();

		await reloaded.getByRole('button', { name: 'Plate clear – start' }).click();
		const dialog = page.getByRole('dialog');
		await expect(dialog.getByRole('heading', { name: 'Send print task' })).toBeVisible();
		await expect(dialog.getByText(filename)).toBeVisible();
		await expect(dialog.getByText('1.20g')).toBeVisible();
		await dialog.getByRole('button', { name: 'Cancel' }).click();
		await expect(dialog).toHaveCount(0);

		const viewButton = (name: string) =>
			page.locator('[data-slot="toggle-group-item"]').filter({ hasText: new RegExp(`^${name}$`) });
		await viewButton('Board').click();
		await expect(page.locator('[data-drop="waiting"]')).toBeVisible();
		await expect(jobCard(page, filename)).toBeVisible();
		await page.reload();
		await expect(page.locator('[data-drop="waiting"]')).toBeVisible();
		await viewButton('List').click();
		await expect(page.getByText('In queue', { exact: true })).toBeVisible();
		await expect(jobCard(page, filename)).toBeVisible();
	} finally {
		await cleanup();
	}

	expect(faults).toEqual([]);
});

test('finished jobs archive without deleting files, stay out of the board, and unarchive', async ({ page, browser }) => {
	await signIn(page, 'boss');
	const ids: string[] = [];
	try {
		for (const name of ['archive-one.gcode', 'archive-two.gcode']) {
			const r = await page.request.post(`/api/queue/upload?name=${name}`, {
				headers: { 'Content-Type': 'application/octet-stream' },
				data: '; test\nG1 X0 Y0\n'
			});
			expect(r.ok()).toBeTruthy();
			const uploaded = await asJson<{ job: { id: string } }>(r);
			ids.push(uploaded.job.id);
			const cancelled = await page.request.patch(`/api/queue/${uploaded.job.id}`, { data: { status: 'cancelled' } });
			expect(cancelled.ok()).toBeTruthy();
		}
		// A user without job-cancel permissions sees the finished job but no archive controls.
		const emma = await browser.newContext();
		try {
			const emmaPage = await emma.newPage();
			await signIn(emmaPage, 'emma');
			await emmaPage.goto('/queue');
			await expect(jobCard(emmaPage, 'archive-one.gcode')).toBeVisible();
			await expect(emmaPage.getByRole('button', { name: 'Archive finished', exact: true })).toHaveCount(0);
			await expect(jobCard(emmaPage, 'archive-one.gcode').getByRole('button', { name: 'Archive', exact: true })).toHaveCount(0);
		} finally {
			await emma.close();
		}
		await page.goto('/queue');
		await expect(jobCard(page, 'archive-one.gcode')).toBeVisible();
		await expect(jobCard(page, 'archive-two.gcode')).toBeVisible();
		await page.getByRole('button', { name: 'Archive finished', exact: true }).click();
		await expect(jobCard(page, 'archive-one.gcode')).toBeHidden();
		await expect(jobCard(page, 'archive-two.gcode')).toBeHidden();
		// The button is gone; focus moves to the Archived toggle instead of the page top.
		const archivedToggle = page.getByRole('button', { name: /Archived/ });
		await expect(archivedToggle).toContainText('2 jobs');
		await expect(archivedToggle).toBeFocused();
		// Undo puts them back, then archive again for the rest of the flow.
		await page.getByRole('button', { name: 'Undo', exact: true }).click();
		await expect(jobCard(page, 'archive-one.gcode')).toBeVisible();
		await expect(jobCard(page, 'archive-two.gcode')).toBeVisible();
		await page.getByRole('button', { name: 'Archive finished', exact: true }).click();
		await expect(jobCard(page, 'archive-one.gcode')).toBeHidden();
		await expect(jobCard(page, 'archive-two.gcode')).toBeHidden();
		await archivedToggle.click();
		await expect(jobCard(page, 'archive-one.gcode')).toBeVisible();
		await expect(jobCard(page, 'archive-two.gcode')).toBeVisible();

		// The board never shows archived jobs.
		await page.getByRole('radio', { name: 'Board' }).click();
		await expect(jobCard(page, 'archive-one.gcode')).toHaveCount(0);
		await expect(jobCard(page, 'archive-two.gcode')).toHaveCount(0);
		await page.getByRole('radio', { name: 'List' }).click();
		const one = jobCard(page, 'archive-one.gcode');
		await one.getByRole('button', { name: 'Unarchive', exact: true }).click();
		await expect(jobCard(page, 'archive-one.gcode')).toBeVisible();
		await expect(page.getByRole('button', { name: /Archived/ })).toContainText('1 job');
		// The file is kept after both archiving and unarchiving.
		const files = await page.request.get('/api/queue');
		const listed = await asJson<{ jobs: { id: string; archived_at?: string | null; status: string }[] }>(files);
		const byId = Object.fromEntries(listed.jobs.map((j) => [j.id, j]));
		expect(byId[ids[0]].status).toBe('cancelled');
		expect(byId[ids[0]].archived_at).toBeFalsy();
		expect(byId[ids[1]].archived_at).toBeTruthy();
		// Remove is offered on an archived job only, warns that the file goes, and deletes it.
		const two = jobCard(page, 'archive-two.gcode');
		await expect(two.getByRole('button', { name: 'Remove', exact: true })).toBeVisible();
		await two.getByRole('button', { name: 'Remove', exact: true }).click();
		const dialog = page.getByRole('alertdialog');
		await expect(dialog).toContainText('file and thumbnail are deleted');
		await expect(dialog).toContainText('print history and outcome stay');
		await expect(dialog).toContainText("Print again will not work afterwards");
		await dialog.getByRole('button', { name: 'Remove', exact: true }).click();
		await expect(jobCard(page, 'archive-two.gcode')).toHaveCount(0);
		const after = await asJson<{ jobs: { id: string }[] }>(await page.request.get('/api/queue'));
		expect(after.jobs.map((j) => j.id)).not.toContain(ids[1]);
		await expect(jobCard(page, 'archive-one.gcode').getByRole('button', { name: 'Remove', exact: true })).toHaveCount(0);
	} finally {
		for (const id of ids) await page.request.delete(`/api/queue/${id}`).catch(() => {});
	}
});

test('features toggle persists; an integration value saves and clears', async ({ page }) => {
	await signIn(page, 'boss');
	const faults = watch(page);
	const restore = async () => {
		await page.request.patch('/api/features', { data: { key: 'print_requests', enabled: true } }).catch(() => {});
		await page.request.patch('/api/features', { data: { key: 'slicer_upload', enabled: false } }).catch(() => {});
		await page.request.patch('/api/integrations', { data: { values: { 'slicer.url': '' } } }).catch(() => {});
	};
	try {
		await page.request.patch('/api/features', { data: { key: 'slicer_upload', enabled: true } });
		await page.goto('/settings/slicer');
		await expect(page.getByRole('heading', { name: 'Slicer & print requests', exact: true })).toBeVisible();
		const sw = page.getByRole('switch', { name: 'Print requests' });
		await expect(sw).toBeChecked();
		await sw.click();
		await expect(sw).not.toBeChecked();

		await page.reload();
		await expect(page.getByRole('heading', { name: 'Slicer & print requests', exact: true })).toBeVisible();
		const swAfterReload = page.getByRole('switch', { name: 'Print requests' });
		await expect(swAfterReload).not.toBeChecked();
		await swAfterReload.click();
		await expect(swAfterReload).toBeChecked();
		await page.reload();
		await expect(page.getByRole('switch', { name: 'Print requests' })).toBeChecked();

		await expect(page.getByRole('heading', { name: 'Slicer & print requests', exact: true })).toBeVisible();
		await expect(page.getByLabel('Slicer URL')).toBeVisible();
		const slicerCard = page.locator('[data-slot="card"]').filter({ has: page.getByLabel('Slicer URL') });
		await page.getByLabel('Slicer URL').fill('https://example.com/slicer');
		await slicerCard.getByRole('button', { name: 'Save', exact: true }).click();
		await expect(page.getByText('Saved', { exact: true })).toBeVisible();

		await page.reload();
		await expect(page.getByRole('heading', { name: 'Slicer & print requests', exact: true })).toBeVisible();
		await expect(page.getByLabel('Slicer URL')).toHaveValue('https://example.com/slicer');
		await page.getByLabel('Slicer URL').fill('');
		await slicerCard.getByRole('button', { name: 'Save', exact: true }).click();
		await expect(page.getByText('Saved', { exact: true })).toBeVisible();

		await page.reload();
		await expect(page.getByRole('heading', { name: 'Slicer & print requests', exact: true })).toBeVisible();
		await expect(page.getByLabel('Slicer URL')).toHaveValue('');
	} finally {
		await restore();
	}

	expect(faults).toEqual([]);
});

test('history and stats load and a print detail opens', async ({ page }) => {
	await signIn(page, 'boss');
	const faults = watch(page);
	await page.goto('/stats');
	await expect(page.getByRole('heading', { name: 'Stats', exact: true })).toBeVisible();
	await expect(page.getByText('Success rate', { exact: true })).toBeVisible();
	await expect(page.getByRole('group', { name: /Filament .* per day/ })).toBeVisible();
	await expect(page.getByText('Filament by material', { exact: true })).toBeVisible();

	await page.getByRole('tab', { name: 'Prints', exact: true }).click();
	const firstPrint = page.locator('a[href^="/stats/print?id="]').first();
	await expect(firstPrint).toBeVisible();
	await firstPrint.click();
	await expect(page).toHaveURL(/\/stats\/print\?id=/);
	await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
	await expect(page.getByLabel('Reference number')).toBeVisible();
	await expect(page.getByText('Printer', { exact: true })).toBeVisible();
	await expect(page.getByText('Filament', { exact: true })).toBeVisible();
	expect(faults).toEqual([]);
});

test('mock CC1 print flow: start, pause, resume, stop', async ({ page }) => {
	test.setTimeout(120_000);
	await signIn(page, 'boss');
	const faults = watch(page);
	const filename = '/local/bike-hook_x6.gcode';
	let jobId: string | undefined;

	const jobStatus = async () => {
		const r = await page.request.get('/api/queue');
		if (!r.ok()) return '';
		const { jobs } = await asJson<{ jobs: { id: string; status: string }[] }>(r);
		return jobs.find((j) => j.id === jobId)?.status ?? '';
	};
	const printerState = async () => {
		const r = await page.request.get('/api/printers');
		if (!r.ok()) return '';
		const printers = await asJson<{ id: string; state?: string }[]>(r);
		return printers.find((p) => p.id === 'mock-cc1')?.state ?? '';
	};

	try {
		const created = await page.request.post('/api/queue/from-printer', {
			data: { printer_id: 'mock-cc1', filename }
		});
		expect(created.ok()).toBeTruthy();
		jobId = (await asJson<{ job: { id: string } }>(created)).job.id;
		const tied = await page.request.patch(`/api/queue/${jobId}`, { data: { printer_id: 'mock-cc1' } });
		expect(tied.ok()).toBeTruthy();
		await expect.poll(jobStatus, { timeout: 15_000 }).toBe('assigned');

		await page.goto('/queue');
		const card = jobCard(page, 'bike-hook_x6.gcode');
		await expect(card.getByText('Ready on Mock CC1')).toBeVisible();
		await card.getByRole('button', { name: 'Plate clear – start' }).click();
		const dialog = page.getByRole('dialog');
		await expect(dialog.getByRole('heading', { name: 'Send print task' })).toBeVisible();
		await dialog.getByRole('button', { name: 'Print', exact: true }).click();
		await expect(dialog).toHaveCount(0);

		await page.goto('/');
		const cc1 = printerCard(page, 'Mock CC1');
		await expect(cc1).toBeVisible();
		await expect(cc1.getByRole('button', { name: 'Pause', exact: true })).toBeVisible({ timeout: 10_000 });
		await expect.poll(printerState, { timeout: 45_000 }).toBe('printing');

		await cc1.getByRole('button', { name: 'Pause', exact: true }).click();
		await expect.poll(printerState, { timeout: 10_000 }).toBe('paused');
		await expect(cc1.getByRole('button', { name: 'Resume', exact: true })).toBeVisible();
		await cc1.getByRole('button', { name: 'Resume', exact: true }).click();
		await expect.poll(printerState, { timeout: 10_000 }).toBe('printing');
		await expect(cc1.getByRole('button', { name: 'Pause', exact: true })).toBeVisible();

		await cc1.getByRole('button', { name: 'Stop', exact: true }).click();
		const confirm = page.getByRole('alertdialog');
		await expect(confirm.getByRole('heading', { name: 'Stop the print on Mock CC1?' })).toBeVisible();
		await confirm.getByRole('button', { name: 'Stop print' }).click();
		await expect(confirm).toHaveCount(0);
		await expect.poll(printerState, { timeout: 10_000 }).toBe('cancelled');
		await expect.poll(jobStatus, { timeout: 10_000 }).toBe('stopped');
		await expect(cc1.getByText('Cancelled', { exact: true }).filter({ visible: true })).toBeVisible();
	} finally {
		if (jobId) await page.request.delete(`/api/queue/${jobId}`).catch(() => {});
	}

	expect(faults).toEqual([]);
});

test('at 360 px the menu opens and closes and bottom navigation reaches the queue', async ({ page }) => {
	await page.setViewportSize({ width: 360, height: 800 });
	await signIn(page, 'boss');
	const faults = watch(page);
	await page.goto('/');
	await expect(page.getByRole('heading', { name: 'Printers', exact: true })).toBeVisible();

	const menuButton = page.getByRole('navigation', { name: 'Main' }).getByRole('button', { name: /More/ });
	await expect(menuButton).toBeVisible();
	await menuButton.click();
	const sheet = page.getByRole('dialog');
	await expect(sheet).toBeVisible();
	await expect(sheet.getByRole('link', { name: 'Settings', exact: true })).toBeVisible();
	await page.keyboard.press('Escape');
	await expect(sheet).toHaveCount(0);

	const bottomNav = page.getByRole('navigation', { name: 'Main' });
	await expect(bottomNav).toBeVisible();
	await bottomNav.getByRole('link', { name: /Queue/ }).click();
	await expect(page).toHaveURL(/\/queue$/);
	await expect(page.getByRole('heading', { name: 'Queue', exact: true })).toBeVisible();
	await expect(page.getByRole('button', { name: /Add to queue/ })).toBeVisible();

	await page.locator('[data-slot="toggle-group-item"]').filter({ hasText: /^Board$/ }).click();
	await expect(page.locator('[data-drop="waiting"]')).toBeVisible();
	await expect(page.locator('[data-drop="check"]')).toBeVisible();
	expect(faults).toEqual([]);
});
