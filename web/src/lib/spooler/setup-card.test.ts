import { describe, expect, it } from 'vitest';
import { render } from 'svelte/server';
import SetupCard from './SetupCard.svelte';

const steps = { printer: false, spoolman: false, notifications: false, users: false };

describe('the setup card', () => {
	it('opens the printer step first and offers the existing add-printer actions', () => {
		const { body } = render(SetupCard, { props: { status: { show: true, steps } } });
		expect(body).toContain('0 of 4 done');
		expect(body).toContain('Find printers');
		expect(body).toContain('Add by address');
		expect(body).toMatch(/aria-expanded="true"[^>]*aria-controls="setup-printer"/);
		expect(body).toContain('aria-label="Dismiss setup"');
	});

	it('says which steps are done to a screen reader, not only with the tick', () => {
		const { body } = render(SetupCard, { props: { status: { show: true, steps: { ...steps, printer: true } } } });
		expect(body).toContain('Add your first printer<span class="sr-only">, done</span>');
		expect(body).toContain('Track filament with Spoolman<span class="sr-only">, not done yet</span>');
		// The next open step links to the page that sets it up.
		expect(body).toMatch(/aria-expanded="true"[^>]*aria-controls="setup-spoolman"/);
		expect(body).toContain('/settings/integrations');
		expect(body).not.toContain('Finish setup');
	});

	it('offers to finish once everything is done', () => {
		const all = { printer: true, spoolman: true, notifications: true, users: true };
		const { body } = render(SetupCard, { props: { status: { show: true, steps: all } } });
		expect(body).toContain('4 of 4 done');
		expect(body).toContain('Finish setup');
	});

	it('lists what else is here with links into Spooler and the guide', () => {
		const { body } = render(SetupCard, { props: { status: { show: true, steps } } });
		for (const t of ['Queue and scheduling', 'History and statistics', 'Planned pauses', 'Backups', 'Plugins', 'Home Assistant']) expect(body).toContain(t);
		expect(body).toContain('https://spooler-v2.github.io/guide/');
	});
});
