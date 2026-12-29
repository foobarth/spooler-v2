<script lang="ts">
	// Webhook and power buttons, as the current settings page. Shown with the
	// webhook_buttons feature and settings.manage; the server checks both.
	import { onDestroy, onMount } from 'svelte';
	import { resolve } from '$app/paths';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { ChevronRight, Plus } from '@lucide/svelte';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import FeaturePanel from '#lib/spooler/FeaturePanel.svelte';
	import ButtonEditor from '#lib/spooler/ButtonEditor.svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import type { PowerMessage } from '#lib/spooler/models.js';

	let adding = $state(false);
	let open = $state<Set<string>>(new Set());
	// Switches found by Load switches, keyed by "vendor|address". In memory only:
	// a convenience for the open editors, not state the server keeps.
	let targets = $state<Record<string, { id: string; name: string }[]>>({});
	const key = (v?: string, u?: string) => `${v ?? ''}|${(u ?? '').trim().replace(/\/+$/, '')}`;
	const toggle = (id: string) => {
		const next = new Set(open);
		if (next.has(id)) next.delete(id);
		else next.add(id);
		open = next;
	};
	const openFromHash = () => {
		const m = location.hash.match(/^#button-(.+)$/);
		if (m) open = new Set([...open, decodeURIComponent(m[1])]);
	};

	onMount(() => {
		live.send({ action: 'list_buttons' });
		// A save the server confirmed: the new draft goes, the saved row stays open.
		live.savedListener = (b) => {
			adding = false;
			open = new Set([...open, b.id]);
		};
		openFromHash();
		window.addEventListener('hashchange', openFromHash);
	});
	// The page keeps the switch lists for every editor, whichever one asked.
	const keepTargets = (msg: PowerMessage) => {
		if (msg.type === 'power_targets') targets[key(msg.vendor, msg.base_url)] = msg.targets ?? [];
	};
	onMount(() => live.powerListeners.add(keepTargets));
	onDestroy(() => {
		live.savedListener = null;
		live.powerListeners.delete(keepTargets);
		window.removeEventListener('hashchange', openFromHash);
	});
	const name = (p: string | null) => (p == null ? 'global' : (live.printers[p]?.name ?? p));
</script>

<SettingsHeader title="Webhook buttons" description="Buttons that send an HTTP request or switch a plug, on a printer card or in the menu.">
	{#snippet actions()}<Button onclick={() => (adding = true)} disabled={adding}><Plus />Add button</Button>{/snippet}
</SettingsHeader>

<FeaturePanel keys={['webhook_buttons']} />

<div class="mt-4 max-w-2xl space-y-3">
	{#if adding}
		<Card.Root class="border-primary/50"><Card.Header><Card.Title class="text-base">New button</Card.Title></Card.Header>
			<Card.Content><ButtonEditor b={null} {targets} oncancel={() => (adding = false)} /></Card.Content></Card.Root>
	{/if}
	{#each live.buttons as b (b.id)}
		{@const placementPrinter = b.placement ? live.printers[b.placement] : null}
		{@const isOpen = open.has(b.id)}
		<Card.Root id="button-{encodeURIComponent(b.id)}" class="scroll-mt-6 gap-0 py-0">
			<div class="flex items-center gap-3 px-4 py-3">
				<button type="button" class="hover:bg-accent flex min-w-0 flex-1 cursor-pointer items-center gap-3 rounded-xl text-left" aria-expanded={isOpen} onclick={() => toggle(b.id)}>
					<span class="min-w-0 flex-1">
						<span class="block font-medium">{b.label || 'New button'}</span>
						<span class="text-muted-foreground block text-xs">{b.kind === 'power' ? 'Power · ' : ''}{b.method || 'POST'} · {b.when === 'idle' ? 'idle only' : 'any time'}{#if !placementPrinter}{' · '}{name(b.placement)}{/if}{b.kind === 'power' && b.auto_off && b.auto_off_mode === 'quiet_hours' ? ' · auto-off in quiet hours' : ''}</span>
					</span>
					<Badge variant="secondary">{b.kind === 'power' ? 'Power' : name(b.placement)}</Badge>
					<ChevronRight class="text-muted-foreground size-4 transition-transform {isOpen ? 'rotate-90' : ''}" />
				</button>
			</div>
			{#if placementPrinter}
				<div class="border-t px-4 py-2 text-xs">
					<a class="text-primary-ink inline-flex items-center gap-1 hover:underline" href="{resolve('/settings/printers')}#printer-{encodeURIComponent(b.placement ?? '')}">Attached to {placementPrinter.name}</a>
				</div>
			{/if}
			<div class="border-t px-4 py-4" hidden={!isOpen}>{#key b.id + (b.vendor ?? '') + (b.label ?? '')}<ButtonEditor {b} {targets} />{/key}</div>
		</Card.Root>
	{:else}
		{#if !adding}<p class="text-muted-foreground text-sm">No buttons yet.</p>{/if}
	{/each}
</div>
