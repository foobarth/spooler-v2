<script lang="ts">
	import * as Card from '#lib/components/ui/card/index.js';
	import { ChevronRight } from '@lucide/svelte';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { live } from './live.svelte';
	import { isSettingsPathActive, settingsGroupsFor } from './settings-sections';

	let { variant = 'sidebar' }: { variant?: 'sidebar' | 'list' } = $props();
	const groups = $derived(settingsGroupsFor(live.perms, (key) => live.enabled(key)));
	const path = $derived(page.url.pathname);
</script>

{#if variant === 'sidebar'}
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
{:else}
	<nav aria-label="Settings sections" class="space-y-6">
		{#each groups as group (group.id)}
			{#if group.items.length}
				<section class="space-y-2">
					<h2 class="text-muted-foreground px-1 text-xs font-medium tracking-wider uppercase">{group.title}</h2>
					<Card.Root class="gap-0 divide-y py-0">
						{#each group.items as item (item.id)}
							<a href={resolve(item.path)}
								class="hover:bg-accent flex items-center gap-3 px-4 py-3 text-sm first:rounded-t-xl last:rounded-b-xl">
								<item.icon class="text-muted-foreground size-4" /><span class="flex-1">{item.label}</span><ChevronRight class="text-muted-foreground size-4" />
							</a>
						{/each}
					</Card.Root>
				</section>
			{/if}
		{/each}
	</nav>
{/if}
