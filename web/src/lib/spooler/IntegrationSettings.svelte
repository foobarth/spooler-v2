<script lang="ts">
	// Editable config fields for an integration group: a flat card with compact
	// two-column fields, switch rows, Test connection and Save in its footer.
	// A feature's fields stay hidden until it is on; saved values stay reviewable.
	import { onMount } from 'svelte';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { toast } from 'svelte-sonner';
	import { Info, LoaderCircle } from '@lucide/svelte';
	import { live } from './live.svelte';
	import { loadFilamentMeta } from './filament-meta.js';
	import type { IntegrationGroup } from './integration-groups';
	import {
		configVisible,
		featureOff,
		groupConfigured,
		groupGateOff,
		showConfiguredSummary,
		splitAdvanced,
		visibleGroupFields
	} from './integration-settings';
	import type { IntegrationField as Field, IntegrationTestResult as Test } from './api-types.js';

	let { groups }: { groups: IntegrationGroup[] } = $props();

	const SOURCE: Record<string, string> = { env: 'From .env', ui: 'Set in Spooler' };
	const sourceLabel = (f: Field) => SOURCE[f.source ?? ''] ?? '';

	let fields = $state<Field[]>([]);
	let tests = $state<Record<string, Test>>({});
	let draft = $state<Record<string, string | number | boolean>>({});
	let loaded = $state(false);
	let saving = $state<string | null>(null);
	let testing = $state<string | null>(null);
	let reviewOpen = $state<Record<string, boolean>>({});
	let helpOpen = $state<Record<string, boolean>>({});

	// Turning a feature back on leaves review mode, so turning it off again starts collapsed.
	$effect(() => {
		for (const g of groups) {
			if (g.feature && reviewOpen[g.prefix] && live.enabled(g.feature)) reviewOpen[g.prefix] = false;
		}
	});

	// keep: what has been typed survives a reload (after Remove), instead of resetting to the saved values.
	function apply(fs: Field[], keep = false) {
		fields = fs;
		const saved = Object.fromEntries(fs.map((f) => [f.key, f.type === 'secret' ? '' : (f.value ?? (f.type === 'bool' ? false : ''))]));
		draft = keep ? { ...saved, ...draft } : saved;
	}
	async function load() {
		const r = await fetch('/api/integrations').catch(() => null);
		if (!r?.ok) return toast.error('Could not load the settings');
		const d = await r.json();
		apply(d.fields);
		tests = d.tests ?? {};
		loaded = true;
	}

	// The Spoolman filament catalogue: a brand's filament types from SpoolmanDB.
	let brands = $state<string[] | null>(null);
	let brand = $state('');
	let importing = $state(false);
	onMount(load);
	// The features arrive after the page does, and with Spoolman off the catalogue answers 403.
	let catalogueAsked = false;
	$effect(() => {
		if (!groups.some((g) => g.prefix === 'spoolman.')) return;
		// The catalogue is part of the Spoolman setup, hidden while the feature is off.
		if (!live.spoolmanOn()) return;
		if (catalogueAsked) return;
		catalogueAsked = true;
		loadFilamentMeta(true).then((d) => {
			brands = d?.brands ?? [];
			brand = brands.find((b) => b.toLowerCase() === 'elegoo') ?? brands[0] ?? '';
		});
	});
	async function importBrand() {
		if (!brand) return toast.error('Pick a brand first');
		importing = true;
		try {
			const r = await fetch('/api/import-filaments', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ brand }) }).catch(() => null);
			const d = await r?.json().catch(() => ({}));
			if (!r?.ok) return toast.error('Import failed: ' + (d?.error || r?.status || 'no answer'));
			if (d.created > 0) toast(`Imported ${d.created} ${brand} filaments into Spoolman`, { description: 'You can now create spools from these in Spoolman, or when adding a spool here.' });
			else toast(`All ${d.total} ${brand} filaments are already in Spoolman (${d.skipped} skipped)`);
		} finally {
			importing = false;
		}
	}

	async function test(key: string) {
		testing = key;
		const r = await fetch(`/api/integrations/${encodeURIComponent(key)}/test`, { method: 'POST' }).catch((e) => e as Error);
		tests[key] = r instanceof Error ? { ok: false, message: r.message } : await r.json().catch(() => ({ ok: false, message: 'No answer' }));
		testing = null;
	}
	async function clear(key: string) {
		const r = await fetch('/api/integrations', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ clear: [key] }) }).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		if (!r?.ok) return toast.error(d?.error || 'Could not clear field');
		apply(d.fields, true);
		draft[key] = '';
		await live.loadFeatures();
		toast('Cleared');
	}
	async function save(g: IntegrationGroup) {
		saving = g.prefix;
		// This card's visible fields only; hidden fields stay as they were on the
		// server, and a blank secret means "unchanged" on the server.
		const values = Object.fromEntries(visibleGroupFields(fields, g, draft).filter((f) => !f.locked).map((f) => [f.key, draft[f.key]]));
		const r = await fetch('/api/integrations', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ values }) }).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		saving = null;
		if (!r?.ok) return toast.error(d?.error || 'Could not save');
		toast('Saved');
		await Promise.all([load(), live.loadFeatures()]);
	}
</script>

{#snippet fieldRow(f: Field, readOnly = false)}
	{#if f.type === 'bool'}
		<div class="flex items-center justify-between gap-4 sm:col-span-2">
			<div class="min-w-0 flex-1">
				<div class="flex flex-wrap items-baseline gap-x-2">
					<Label for="i-{f.key}" class="font-normal">{f.label}</Label>
					{#if sourceLabel(f)}<span class="text-muted-foreground text-3xs">{sourceLabel(f)}</span>{/if}
				</div>
				{#if f.locked}<div class="text-warning mt-0.5 text-xs">Locked by server configuration</div>{/if}
			</div>
			<Switch id="i-{f.key}" checked={!!draft[f.key]} disabled={f.locked || readOnly} onCheckedChange={(v) => (draft[f.key] = v)} />
		</div>
	{:else}
		<div class="space-y-1.5 {f.type === 'path' ? 'sm:col-span-2' : ''}">
			<div class="flex flex-wrap items-baseline gap-x-2">
				<Label for="i-{f.key}" class="font-normal">{f.label}</Label>
				{#if sourceLabel(f)}<span class="text-muted-foreground text-3xs">{sourceLabel(f)}</span>{/if}
			</div>
			<div class="flex gap-2">
				<Input id="i-{f.key}" class="min-w-0 flex-1" type={f.type === 'secret' ? 'password' : f.type === 'int' ? 'number' : 'text'} autocomplete="off" disabled={f.locked || readOnly}
					placeholder={f.type === 'secret' ? (f.set ? '•••• (leave blank to keep)' : 'Not set') : ''}
					value={draft[f.key] as string} oninput={(e) => (draft[f.key] = e.currentTarget.value)} />
				{#if f.type === 'secret' && f.set}<Button size="sm" variant="secondary" disabled={readOnly} onclick={() => clear(f.key)}>Remove</Button>{/if}
			</div>
			{#if f.locked}<span class="text-warning text-xs">Locked by server configuration</span>{/if}
		</div>
	{/if}
{/snippet}

{#if !loaded}
	<p class="text-muted-foreground flex items-center gap-2 text-sm"><LoaderCircle class="size-4 animate-spin" />Loading…</p>
{:else}
	<div class="max-w-2xl space-y-3">
		{#each groups as g (g.title)}
			{@const featureOn = !g.feature || live.enabled(g.feature)}
			{@const featureIsOff = featureOff(g, featureOn)}
			{@const configured = groupConfigured(fields, g)}
			{@const review = !!reviewOpen[g.prefix]}
			{@const summary = showConfiguredSummary(g, featureOn, configured)}
			{@const configOpen = configVisible(g, featureOn, review)}
			{@const visible = visibleGroupFields(fields, g, draft)}
			{@const gateOff = groupGateOff(g, draft)}
			{#if summary}
				<Card.Root class="gap-0 py-0">
					<div class="flex items-center gap-3 px-4 py-3">
						<div class="min-w-0 flex-1">
							<div class="text-sm font-medium">{g.title}</div>
							<div class="text-muted-foreground text-xs">Configured · saved settings are kept while this is off</div>
						</div>
						<Button size="sm" variant="secondary" aria-expanded={review} onclick={() => (reviewOpen[g.prefix] = !review)}>{review ? 'Hide' : 'Review'}</Button>
					</div>
				</Card.Root>
			{/if}
			{#if configOpen && visible.length}
				{@const shownFields = splitAdvanced(visible, g)}
				<Card.Root class="gap-0 py-0">
					{#if g.help || g.note}
						<Card.Header class="flex flex-col gap-2 px-4 pt-3 pb-0">
							{#if g.note}<p class="text-xs">{g.note}</p>{/if}
							{#if g.help}
								<Button size="sm" variant="ghost" class="text-muted-foreground hover:text-foreground h-7 self-start px-1.5 text-xs" aria-expanded={!!helpOpen[g.prefix]} aria-label={helpOpen[g.prefix] ? `Hide setup help for ${g.title}` : `Setup help for ${g.title}`} onclick={() => (helpOpen[g.prefix] = !helpOpen[g.prefix])}><Info class="size-4" aria-hidden="true" />{helpOpen[g.prefix] ? 'Hide setup help' : 'Setup help'}</Button>
								{#if helpOpen[g.prefix]}<p class="text-muted-foreground text-xs leading-relaxed">{g.help}</p>{/if}
							{/if}
						</Card.Header>
					{/if}
					<Card.Content class="grid grid-cols-1 gap-x-4 gap-y-3 px-4 py-4 sm:grid-cols-2">
						{#each shownFields.basic as f (f.key)}
							{@render fieldRow(f, featureIsOff)}
						{/each}
						{#if shownFields.advanced.length}
							<details class="sm:col-span-2">
								<summary class="text-muted-foreground hover:text-foreground cursor-pointer text-xs font-medium">Show advanced</summary>
								<div class="mt-3 grid grid-cols-1 gap-x-4 gap-y-3 sm:grid-cols-2">
									{#each shownFields.advanced as f (f.key)}
										{@render fieldRow(f, featureIsOff)}
									{/each}
								</div>
							</details>
						{/if}
						{#if g.prefix === 'spoolman.' && featureOn}
							<div class="space-y-2 rounded-lg border p-3 sm:col-span-2">
								<div class="flex flex-wrap items-center gap-2">
									<span class="text-sm font-medium">Spoolman filament catalogue</span>
									<a class="text-muted-foreground hover:text-foreground text-xs underline underline-offset-2" href="https://spooler-v2.github.io/guide/spools/" target="_blank" rel="noopener">Guide</a>
								</div>
								<p class="text-muted-foreground text-xs">Adds a brand's filament types from SpoolmanDB to Spoolman (types only, not spools).</p>
								<div class="flex flex-wrap items-center gap-2">
									<select bind:value={brand} class="border-input bg-background h-8 rounded-md border px-2 text-sm" aria-label="Brand">
										{#if brands === null}<option value="">Loading brands…</option>
										{:else if !brands.length}<option value="">Could not load brands</option>
										{:else}{#each brands as b (b)}<option value={b}>{b}</option>{/each}{/if}
									</select>
									<Button size="sm" variant="secondary" disabled={importing || !brand} title="Import this brand's filaments from SpoolmanDB" onclick={importBrand}>{importing ? 'Importing…' : 'Import'}</Button>
								</div>
							</div>
						{/if}
					</Card.Content>
					<Card.Footer class="flex flex-wrap items-center gap-3 border-t px-4 py-3">
						{#if g.test && !featureIsOff}
							<Button size="sm" variant="secondary" disabled={testing === g.test} onclick={() => test(g.test!)}>{testing === g.test ? 'Testing…' : 'Test connection'}</Button>
							{#if tests[g.test]}<span class="text-xs {tests[g.test]?.ok ? 'text-success' : 'text-danger'}">{tests[g.test]?.message}</span>{/if}
						{/if}
						{#if featureIsOff}
							<span class="text-muted-foreground text-xs">This feature is off; turn it on above to change these settings.</span>
						{:else if gateOff && g.offHint}
							<span class="text-muted-foreground text-xs">{g.offHint}</span>
						{/if}
						{#if !featureIsOff}
							<Button size="sm" class="ml-auto" onclick={() => save(g)} disabled={saving === g.prefix}>{saving === g.prefix ? 'Saving…' : 'Save'}</Button>
						{/if}
					</Card.Footer>
				</Card.Root>
			{/if}
		{/each}
	</div>
{/if}
