<script lang="ts">
	// Optional modules: features that have no settings page of their own, plus
	// the read-only server settings that only .env can change.
	import { onMount } from 'svelte';
	import * as Card from '#lib/components/ui/card/index.js';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import FeaturePanel from '#lib/spooler/FeaturePanel.svelte';

	let server = $state<Record<string, string | number | boolean> | null>(null);
	let serverError = $state('');

	onMount(async () => {
		const r = await fetch('/api/integrations').catch(() => null);
		if (!r?.ok) {
			serverError = 'Could not load server settings.';
			return;
		}
		const d = await r.json().catch(() => null);
		if (!d || typeof d !== 'object') {
			serverError = 'Could not load server settings.';
			return;
		}
		server = d.server_settings ?? {};
	});
</script>

<SettingsHeader title="Optional modules" description="Optional features without their own settings page." />

<div class="max-w-2xl space-y-6">
	<FeaturePanel keys={['statistics', 'service_log', 'update_check']} />

	<section class="space-y-2">
		<h2 class="text-muted-foreground px-1 text-xs font-medium tracking-wider uppercase">Server setup (change in .env)</h2>
		<Card.Root>
			<Card.Content>
				{#if serverError}
					<p class="text-danger text-sm" role="alert">{serverError}</p>
				{:else if server === null}
					<p class="text-muted-foreground text-sm">Loading server settings…</p>
				{:else if Object.keys(server).length}
					<dl class="grid grid-cols-1 gap-y-1 text-xs sm:grid-cols-[auto_1fr] sm:gap-x-6">
						{#each Object.entries(server) as [k, v] (k)}
							<dt class="text-muted-foreground">{k}</dt>
							<dd class="font-mono break-all">{String(v)}</dd>
						{/each}
					</dl>
				{:else}
					<p class="text-muted-foreground text-sm">No server settings reported.</p>
				{/if}
			</Card.Content>
		</Card.Root>
	</section>
</div>
