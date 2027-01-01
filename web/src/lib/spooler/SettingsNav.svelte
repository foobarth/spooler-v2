<script lang="ts">
	import * as Card from '#lib/components/ui/card/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Check, ChevronRight, Search, X } from '@lucide/svelte';
	import { tick } from 'svelte';
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { live } from './live.svelte';
	import { isSettingsPathActive, settingsGroupsFor } from './settings-sections';
	import { searchSettings, type SettingsMatch } from './settings-search';

	let { variant = 'sidebar' }: { variant?: 'sidebar' | 'list' } = $props();
	const uid = $props.id();
	const groups = $derived(settingsGroupsFor(live.perms, (key) => live.enabled(key)));
	const path = $derived(page.url.pathname);
	let query = $state('');
	let active = $state(0);
	let searchInput = $state<HTMLInputElement | null>(null);
	const trimmed = $derived(query.trim());
	const matches = $derived(trimmed ? searchSettings(groups, trimmed, live.features) : []);
	const current = $derived(matches.length ? Math.min(active, matches.length - 1) : -1);
	const listId = $derived(`${uid}-results`);
	const optionId = (id: string) => `${uid}-option-${id}`;
	const activeId = $derived(current >= 0 && matches[current] ? optionId(matches[current].item.id) : undefined);

	function setQuery(value: string) {
		query = value;
		active = 0;
	}
	function moveActive(next: number) {
		active = next;
		void tick().then(() => {
			const match = matches[next];
			if (match) document.getElementById(optionId(match.item.id))?.scrollIntoView({ block: 'nearest' });
		});
	}
	function clearSearch() {
		setQuery('');
	}
	function choose(match: SettingsMatch) {
		clearSearch();
		void goto(resolve(match.item.path));
	}
	function onkeydown(event: KeyboardEvent) {
		if (event.key === 'ArrowDown') {
			if (!matches.length) return;
			event.preventDefault();
			moveActive(Math.min(current + 1, matches.length - 1));
		} else if (event.key === 'ArrowUp') {
			if (!matches.length) return;
			event.preventDefault();
			moveActive(Math.max(current - 1, 0));
		} else if (event.key === 'Enter') {
			if (current < 0) return;
			event.preventDefault();
			choose(matches[current]);
		} else if (event.key === 'Escape') {
			event.preventDefault();
			if (query) clearSearch();
			else searchInput?.blur();
		}
	}
</script>

{#snippet searchBox()}
	<div class="relative">
		<Search class="text-muted-foreground pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2" aria-hidden="true" />
		<Input bind:ref={searchInput} type="text" value={query} oninput={(e) => setQuery(e.currentTarget.value)} {onkeydown}
			role="combobox" aria-autocomplete="list" aria-haspopup="listbox"
			aria-expanded={!!trimmed && matches.length > 0}
			aria-controls={trimmed && matches.length ? listId : undefined}
			aria-activedescendant={activeId}
			aria-label="Search settings" placeholder="Search settings" autocomplete="off" class="h-9 pr-8 pl-8 text-sm" />
		{#if query}
			<button type="button" aria-label="Clear search" class="text-muted-foreground hover:text-foreground absolute top-1/2 right-1.5 grid size-6 -translate-y-1/2 place-items-center rounded-md" onclick={() => { clearSearch(); searchInput?.focus(); }}>
				<X class="size-4" />
			</button>
		{/if}
	</div>
{/snippet}

{#snippet resultLink(match: SettingsMatch, index: number, compact: boolean)}
	{@const selected = index === current}
	<a href={resolve(match.item.path)} id={optionId(match.item.id)} role="option" aria-selected={selected} tabindex="-1"
		aria-current={isSettingsPathActive(path, match.item.path) ? 'page' : undefined}
		onclick={clearSearch} onmouseenter={() => (active = index)}
		class={compact
			? `flex items-start gap-2 rounded-md px-2 py-1.5 text-sm ${selected ? 'bg-accent text-foreground' : 'text-muted-foreground hover:bg-accent hover:text-foreground'}`
			: `hover:bg-accent flex items-start gap-3 px-4 py-3 ${selected ? 'bg-accent' : ''}`}>
		<match.item.icon class={compact ? 'mt-0.5 size-4 shrink-0' : 'text-muted-foreground mt-0.5 size-4 shrink-0'} aria-hidden="true" />
		<span class="min-w-0 flex-1">
			<span class={compact ? 'block truncate font-medium' : 'block text-sm font-medium'}>{match.item.label}</span>
			<span class={compact ? 'text-muted-foreground block truncate text-2xs' : 'text-muted-foreground mt-0.5 block text-xs'}>{match.group.title} · {match.context}</span>
		</span>
		{#if selected}
			<Check class="text-primary-ink mt-0.5 size-4 shrink-0" aria-hidden="true" />
		{:else if compact}
			<span class="size-4 shrink-0" aria-hidden="true"></span>
		{:else}
			<ChevronRight class="text-muted-foreground size-4 shrink-0" aria-hidden="true" />
		{/if}
	</a>
{/snippet}

{#snippet resultsNav(compact: boolean)}
	<nav aria-label="Settings search results">
		{#if compact}
			<div id={listId} role="listbox" aria-label="Settings search results" class="space-y-0.5">
				{#each matches as match, index (match.item.id)}
					{@render resultLink(match, index, true)}
				{/each}
			</div>
		{:else}
			<Card.Root id={listId} role="listbox" aria-label="Settings search results" class="gap-0 divide-y py-0">
				{#each matches as match, index (match.item.id)}
					{@render resultLink(match, index, false)}
				{/each}
			</Card.Root>
		{/if}
	</nav>
{/snippet}

{#if variant === 'sidebar'}
	<div class="space-y-3">
		{@render searchBox()}
		{#if trimmed}
			{#if matches.length}
				{@render resultsNav(true)}
			{:else}
				<p class="text-muted-foreground px-2 py-2 text-xs" role="status">No settings match “{trimmed}”.</p>
			{/if}
		{:else}
			<nav aria-label="Settings sections" class="space-y-5">
				{#each groups as group (group.id)}
					{#if group.items.length}
						<div>
							<h2 class="text-muted-foreground px-2 pb-1 text-2xs font-semibold tracking-wider uppercase">{group.title}</h2>
							<div class="space-y-0.5">
								{#each group.items as item (item.id)}
									{@const active = isSettingsPathActive(path, item.path)}
									<a href={resolve(item.path)} aria-current={active ? 'page' : undefined}
										class="flex items-center gap-2.5 rounded-md px-2 py-1.5 text-sm {active ? 'bg-primary/15 text-primary-ink font-medium' : 'text-muted-foreground hover:bg-accent hover:text-foreground'}">
										<item.icon class="size-4 shrink-0" /><span class="truncate">{item.label}</span>
									</a>
								{/each}
							</div>
						</div>
					{/if}
				{/each}
			</nav>
		{/if}
		{#if trimmed && matches.length}
			<span class="sr-only" role="status" aria-live="polite">{matches.length} setting{matches.length === 1 ? '' : 's'} found</span>
		{/if}
	</div>
{:else}
	<div class="space-y-4">
		{@render searchBox()}
		{#if trimmed}
			{#if matches.length}
				{@render resultsNav(false)}
			{:else}
				<p class="text-muted-foreground px-1 py-4 text-sm" role="status">No settings match “{trimmed}”.</p>
			{/if}
		{:else}
			<nav aria-label="Settings sections" class="space-y-6">
				{#each groups as group (group.id)}
					{#if group.items.length}
						<section class="space-y-2">
							<h2 class="text-muted-foreground px-1 text-xs font-medium tracking-wider uppercase">{group.title}</h2>
							<Card.Root class="gap-0 divide-y py-0">
								{#each group.items as item (item.id)}
									<a href={resolve(item.path)}
										class="hover:bg-accent flex items-start gap-3 px-4 py-3 text-sm first:rounded-t-xl last:rounded-b-xl">
										<item.icon class="text-muted-foreground mt-0.5 size-4 shrink-0" />
										<span class="min-w-0 flex-1">
											<span class="block">{item.label}</span>
											<span class="text-muted-foreground mt-0.5 block text-xs">{item.description}</span>
										</span>
										<ChevronRight class="text-muted-foreground size-4 shrink-0" />
									</a>
								{/each}
							</Card.Root>
						</section>
					{/if}
				{/each}
			</nav>
		{/if}
		{#if trimmed && matches.length}
			<span class="sr-only" role="status" aria-live="polite">{matches.length} setting{matches.length === 1 ? '' : 's'} found</span>
		{/if}
	</div>
{/if}
