<script lang="ts">
	// Switch one or more server features on or off, inline on the page they configure.
	import { onMount } from 'svelte';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { TriangleAlert } from '@lucide/svelte';
	import { toast } from 'svelte-sonner';
	import { ask } from './confirm.svelte';
	import { live } from './live.svelte';
	import type { FeatureInfo as F } from './api-types.js';

	let { keys }: { keys: string[] } = $props();
	const features = $derived(live.features as unknown as Record<string, F>);
	const canManage = $derived(live.perms.includes('settings.manage'));
	let loginOff = $state(false);
	// A rejected or cancelled change must put the switch back: remount it to reset bits-ui's local state.
	let rev = $state<Record<string, number>>({});

	onMount(async () => {
		const r = await fetch('/api/security-status').catch(() => null);
		if (r?.ok) loginOff = (await r.json()).auth_enabled === false;
	});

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
		{#if loginOff}
			<p class="flex gap-2 rounded-lg border border-warning/40 bg-warning/10 p-3 text-sm text-warning">
				<TriangleAlert class="size-4 shrink-0" />Login is switched off (AUTH_ENABLED=false). Anyone on your network can use Spooler, so features that act on the printers are locked off.
			</p>
		{/if}
		<Card.Root class="gap-0 divide-y py-0">
			{#each keys as k (k)}
				{@const f = features[k]}
				{#if f}
					<div class="flex items-center gap-4 px-4 py-3">
						<div class="min-w-0 flex-1">
							<div class="text-sm font-medium">{f.name}</div>
							<div class="text-muted-foreground text-xs">{f.description}</div>
							{#if f.locked}<div class="mt-1 text-xs text-warning">{f.lock_reason || 'Locked off by server configuration'}</div>
							{:else if f.missing}<div class="mt-1 text-xs text-warning">Needs settings on this page first.</div>{/if}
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
