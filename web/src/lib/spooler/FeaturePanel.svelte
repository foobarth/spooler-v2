<script lang="ts">
	// Switch one or more server features on or off, inline on the page they configure.
	import * as Card from '#lib/components/ui/card/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { toast } from 'svelte-sonner';
	import { ask } from './confirm.svelte';
	import { live } from './live.svelte';
	import { BookOpen } from '@lucide/svelte';
	import { featureGuideUrl } from './feature-guides';
	import { WARNING_BADGE } from './badges';
	import type { FeatureInfo as F } from './api-types.js';

	let { keys }: { keys: string[] } = $props();
	const features = $derived(live.features as unknown as Record<string, F>);
	const canManage = $derived(live.perms.includes('settings.manage'));
	// A rejected or cancelled change must put the switch back: remount it to reset bits-ui's local state.
	let rev = $state<Record<string, number>>({});

	async function toggle(f: F, enabled: boolean) {
		let ok = false;
		if (!(enabled && f.risky && !(await ask({ title: `${f.name} is marked risky. Enable it?`, action: 'Enable' })))) {
			const r = await fetch('/api/features', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ key: f.key, enabled }) }).catch(() => null);
			const d = await r?.json().catch(() => ({}));
			if (r?.ok) {
				live.applyFeatures(d.features);
				ok = true;
			} else {
				toast.error(d?.error || 'Could not update feature');
			}
		}
		if (!ok) rev[f.key] = (rev[f.key] ?? 0) + 1;
	}
</script>

{#if canManage}
	<div class="max-w-2xl space-y-3">
		<Card.Root class="gap-0 divide-y py-0">
			{#each keys as k (k)}
				{@const f = features[k]}
				{#if f}
					<div class="flex items-center gap-4 px-4 py-3">
						<div class="min-w-0 flex-1">
							<div class="flex flex-wrap items-center gap-2">
								<span class="text-sm font-medium">{f.name}</span>
								{#if f.risky}<Badge variant="secondary" class={WARNING_BADGE}>Risky</Badge>{/if}
								<a class="text-muted-foreground hover:text-foreground inline-flex size-6 items-center justify-center rounded-sm" href={featureGuideUrl(f.key)} target="_blank" rel="noopener" aria-label={`Open the guide for ${f.name}`} title="Open the guide"><BookOpen class="size-4" aria-hidden="true" /></a>
							</div>
							<div class="text-muted-foreground text-xs">{f.description}</div>
							{#if f.locked}<div class="text-warning mt-1 text-xs">{f.lock_reason || 'Locked off by server configuration'}</div>
							{:else if f.missing}<div class="text-warning mt-1 text-xs">{f.enabled ? 'Needs settings on this page first.' : 'Switch on to enter its settings on this page.'}</div>{/if}
						</div>
						{#key rev[k] ?? 0}
							<Switch checked={f.enabled} disabled={f.locked} aria-label={f.name} onCheckedChange={(v) => toggle(f, v)} />
						{/key}
					</div>
				{/if}
			{/each}
		</Card.Root>
	</div>
{/if}
