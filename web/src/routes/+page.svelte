<script lang="ts">
	import { onMount } from 'svelte';
	import { resolve } from '$app/paths';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import * as Card from '#lib/components/ui/card/index.js';
	import PrinterCard from '#lib/spooler/PrinterCard.svelte';
	import SpoolPicker from '#lib/spooler/SpoolPicker.svelte';
	import ControlDialog from '#lib/spooler/ControlDialog.svelte';
	import FileBrowser from '#lib/spooler/FileBrowser.svelte';
	import PrintOptions from '#lib/spooler/PrintOptions.svelte';
	import AddPrinterDialog from '#lib/spooler/AddPrinterDialog.svelte';
	import SetupCard from '#lib/spooler/SetupCard.svelte';
	import { loadOnboarding, type OnboardingStatus } from '#lib/spooler/onboarding.js';
	import { gridMin } from '#lib/spooler/printer-layout.js';
	import { live } from '#lib/spooler/live.svelte.js';
	import { history } from '#lib/spooler/history.svelte.js';
	import { queueCounts } from '#lib/spooler/nav.svelte.js';
	import { requests } from '#lib/spooler/requests.svelte.js';
	import { inboxCount } from '#lib/spooler/requests.js';
	import { isActive } from '#lib/spooler/view.js';
	import { Search, Plus, Printer, Inbox, Wifi, WifiOff, ListOrdered } from '@lucide/svelte';

	const printers = $derived(Object.values(live.printers).sort((a, b) => a.name.localeCompare(b.name)));
	const online = $derived(printers.filter((p) => p.connected).length);
	const printing = $derived(printers.filter(isActive).length);
	const q = $derived(queueCounts());
	// Adding and scanning for printers needs printers.manage, like the current frontend.
	const canManage = $derived(live.perms.includes('printers.manage'));
	// The first-run setup checklist (#376) is for whoever manages settings.
	const canSetUp = $derived(live.perms.includes('settings.manage'));
	let onboarding = $state<OnboardingStatus | null>(null);
	// Read it once allowed, and again when the printer count changes (a printer
	// added here or in another tab ticks its step).
	$effect(() => {
		if (!canSetUp) return;
		void printers.length;
		loadOnboarding().then((s) => (onboarding = s));
	});

	const inbox = $derived(inboxCount(q.inbox, requests.list, requests.manage));
	// One line on a phone, so the printers come first; tiles where there is room. "of" only when some are missing.
	const summary = $derived([
		{ icon: Printer, value: `${printing}`, label: 'printing' },
		{ icon: Wifi, value: online === printers.length ? `${online}` : `${online} of ${printers.length}`, label: 'online' },
		{ icon: ListOrdered, value: `${q.waiting}`, label: 'in queue' },
		{ icon: Inbox, value: `${inbox}`, label: 'in inbox' }
	]);

	// Today's date and the time, in the browser's own language and clock (24 h or 12 h).
	let summaryWidth = $state(0);
	const railWidth = $derived(Math.max(280, Math.round((summaryWidth - 3 * 16) / 4)));
	let now = $state(new Date());
	onMount(() => {
		const t = setInterval(() => (now = new Date()), 10_000);
		return () => clearInterval(t);
	});
	const today = $derived(now.toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'long' }));
	const clock = $derived(now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }));
	// The printer cards show the last finished print while idle; one fetch, kept
	// current by the live history messages (see history.svelte.ts).
	onMount(() => {
		if (!history.loaded) history.load();
	});
	const loginUrl = `${resolve('/login')}?next=${encodeURIComponent(resolve('/'))}`;

	// Fewer, roomier cards rather than squeezed ones: the grid's smallest column follows the count.
	// auto-fit (not auto-fill) lets a lone card fill the row.
	const gridCols = $derived(
		gridMin(printers.length) === 420
			? 'grid-cols-[repeat(auto-fit,minmax(min(100%,420px),1fr))]'
			: 'grid-cols-[repeat(auto-fit,minmax(min(100%,560px),1fr))]'
	);
</script>

<header class="mb-4 flex flex-wrap items-end gap-3 md:mb-6">
				<div class="min-w-0 flex-1">
					<h1 class="text-xl font-semibold tracking-tight md:text-2xl">Printers</h1>
					<p class="text-muted-foreground text-sm first-letter:uppercase">
						{today} · <time class="tabular-nums">{clock}</time>{#if !printers.length} · {live.connected ? 'no printers yet' : 'connecting…'}{/if}
					</p>
				</div>
				<div class="flex w-full flex-wrap items-center gap-2 sm:w-auto sm:justify-end md:gap-3">
					{#if !live.connected}
						<Badge variant="outline" class="hidden gap-1.5 border-warning/40 text-warning md:flex"><WifiOff class="size-3.5" />Reconnecting</Badge>
					{/if}
					{#if printers.length === 0 && canManage}
						<Button variant="outline" disabled={live.scanning} onclick={() => (live.addPrinter = { scan: true })} aria-label="Discover"><Search /><span class="hidden sm:inline">{live.scanning ? 'Scanning…' : 'Discover'}</span></Button>
						<Button onclick={() => (live.addPrinter = {})} aria-label="Add printer"><Plus /><span class="hidden sm:inline">Add printer</span></Button>
					{/if}
				</div>
			</header>

			{#if live.needsLogin}
				<Card.Root class="mb-6 border-warning/40">
					<Card.Content class="flex items-center gap-3">
						<span class="flex-1">You're not signed in to Spooler.</span>
						<Button href={loginUrl}>Sign in</Button>
					</Card.Content>
				</Card.Root>
			{/if}

			{#if canSetUp && onboarding?.show}
				<SetupCard bind:status={onboarding} />
			{/if}

			{#if printers.length}
				<ul class="mb-4 flex flex-wrap justify-between gap-x-3 gap-y-1 text-sm md:mb-6 md:grid md:grid-cols-4 md:gap-4" aria-label="Summary" bind:clientWidth={summaryWidth}>
					{#each summary as s (s.label)}
						<li class="md:bg-card md:ring-foreground/10 md:flex md:items-center md:gap-3 md:rounded-xl md:px-4 md:py-3.5 md:ring-1">
							<span class="bg-muted hidden size-9 shrink-0 place-items-center rounded-lg md:grid"><s.icon class="text-muted-foreground size-4" aria-hidden="true" /></span>
							<span class="md:flex md:min-w-0 md:flex-col-reverse">
								<b class="font-semibold tabular-nums md:text-lg md:leading-tight">{s.value}</b>
								<span class="text-muted-foreground md:first-letter:uppercase">{s.label}</span>
							</span>
						</li>
					{/each}
				</ul>
			{/if}

			<!-- As many columns as fit, each card at least 560 px (420 with four or more printers),
			     so cards are roomy instead of squeezed. -->
			{#if printers.length}
				<div class="printer-grid grid items-start gap-4 {gridCols}" style:--summary-rail="{railWidth}px">
					{#each printers as p (p.id)}<PrinterCard {p} spools={live.spools} />{/each}
				</div>
			{:else if live.connected}
				<Card.Root class="border border-dashed bg-transparent ring-0">
					<Card.Content class="items-center gap-1.5 py-10 text-center">
						<Printer class="text-muted-foreground size-8" />
						<div class="font-medium">No printers yet</div>
						<p class="text-muted-foreground max-w-md text-sm">
							{#if canManage}Use Discover or Add printer above, or add{:else}Add{/if} one in
							<a class="whitespace-nowrap underline underline-offset-2 hover:no-underline" href={resolve('/settings/printers')}>Settings → Printers</a>.
						</p>
					</Card.Content>
				</Card.Root>
			{/if}


<SpoolPicker />
<ControlDialog />
<FileBrowser />
<PrintOptions />
<AddPrinterDialog />

<style>
	/* The printer card's right rail matches one column of the summary tiles above. */
	@media (min-width: 768px) {
		.printer-grid {
			--rail-width: var(--summary-rail);
		}
	}
</style>

