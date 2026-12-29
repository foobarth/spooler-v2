<script lang="ts">
	// Editable config fields for a set of integration groups, where each value
	// comes from, Test connection, Clear and Save. Used by the MQTT, Spoolman,
	// Slicer and Camera settings pages.
	import { onMount } from 'svelte';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { toast } from 'svelte-sonner';
	import { ChevronRight, LoaderCircle } from '@lucide/svelte';
	import { live } from './live.svelte';
	import { loadFilamentMeta } from './filament-meta.js';
	import type { IntegrationGroup } from './integration-groups';
	import type { IntegrationField as Field, IntegrationTestResult as Test } from './api-types.js';

	let { groups }: { groups: IntegrationGroup[] } = $props();

	const SOURCE: Record<string, string> = { env: 'From environment variable', ui: 'Custom', default: 'Default' };

	let fields = $state<Field[]>([]);
	let tests = $state<Record<string, Test>>({});
	let draft = $state<Record<string, string | number | boolean>>({});
	let loaded = $state(false);
	let saving = $state(false);
	let testing = $state<string | null>(null);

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
		if (!live.spoolmanOn()) {
			if (live.features.spoolman) brands = []; // known to be off: no catalogue, say so instead of "Loading"
			return;
		}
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
	async function save() {
		saving = true;
		// Every field on the page; a blank secret means "unchanged" on the server.
		const values = Object.fromEntries(fields.filter((f) => groups.some((g) => f.key.startsWith(g.prefix)) && !f.locked).map((f) => [f.key, draft[f.key]]));
		const r = await fetch('/api/integrations', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ values }) }).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		saving = false;
		if (!r?.ok) return toast.error(d?.error || 'Could not save');
		toast('Saved');
		await Promise.all([load(), live.loadFeatures()]);
	}
</script>

{#if !loaded}
	<p class="text-muted-foreground flex items-center gap-2 text-sm"><LoaderCircle class="size-4 animate-spin" />Loading…</p>
{:else}
	<div class="max-w-2xl space-y-3">
		{#each groups as g (g.title)}
			{@const gf = fields.filter((f) => f.key.startsWith(g.prefix))}
			{#if gf.length}
				<Card.Root class="gap-0 py-0">
					<details class="group" open>
						<summary class="hover:bg-accent flex cursor-pointer list-none items-center gap-3 rounded-xl px-4 py-3">
							<span class="flex-1 font-medium">{g.title}</span>
							{#if g.test && tests[g.test]}<span class="text-xs {tests[g.test]?.ok ? 'text-success' : 'text-danger'}">{tests[g.test]?.ok ? 'Connected' : 'Failed'}</span>{/if}
							<ChevronRight class="text-muted-foreground size-4 transition-transform group-open:rotate-90" />
						</summary>
						<div class="space-y-4 border-t px-4 py-4">
							{#if g.help}<p class="text-muted-foreground text-xs">{g.help}</p>{/if}
							{#each gf as f (f.key)}
								<div class="space-y-1.5">
									{#if f.type === 'bool'}
										<div class="flex items-center justify-between gap-3"><Label for="i-{f.key}" class="font-normal">{f.label}</Label><Switch id="i-{f.key}" checked={!!draft[f.key]} disabled={f.locked} onCheckedChange={(v) => (draft[f.key] = v)} /></div>
									{:else}
										<Label for="i-{f.key}" class="font-normal">{f.label}</Label>
										<div class="flex gap-2">
											<Input id="i-{f.key}" type={f.type === 'secret' ? 'password' : f.type === 'int' ? 'number' : 'text'} autocomplete="off" disabled={f.locked}
												placeholder={f.type === 'secret' ? (f.set ? '•••• (leave blank to keep)' : 'Not set') : ''}
												value={draft[f.key] as string} oninput={(e) => (draft[f.key] = e.currentTarget.value)} />
											{#if f.type === 'secret' && f.set}<Button size="sm" variant="secondary" onclick={() => clear(f.key)}>Remove</Button>{/if}
										</div>
									{/if}
									<div class="flex flex-wrap items-center gap-2">
										<Badge variant="outline" class="text-3xs">{SOURCE[f.source ?? 'default'] ?? 'Default'}</Badge>
										{#if f.locked}<span class="text-xs text-warning">Locked by server configuration</span>{/if}
									</div>
								</div>
							{/each}
							{#if g.test}
								<div class="flex flex-wrap items-center gap-3">
									<Button size="sm" variant="secondary" disabled={testing === g.test} onclick={() => test(g.test!)}>{testing === g.test ? 'Testing…' : 'Test connection'}</Button>
									{#if tests[g.test]}<span class="text-xs {tests[g.test]?.ok ? 'text-success' : 'text-danger'}">{tests[g.test]?.message}</span>{/if}
								</div>
							{/if}
							{#if g.prefix === 'spoolman.'}
								<div class="space-y-2 rounded-lg border p-3">
									<div class="text-sm font-medium">Spoolman filament catalogue</div>
									<p class="text-muted-foreground text-xs">Adds a brand's filament types (material, colour, weight) from the open SpoolmanDB to Spoolman so you can pick them when adding a spool. It creates filament types only, not spools, and skips any that already exist. Needs Spoolman running and internet access.</p>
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
						</div>
					</details>
				</Card.Root>
			{/if}
		{/each}

		<Button onclick={save} disabled={saving}>{saving ? 'Saving…' : 'Save'}</Button>
	</div>
{/if}
