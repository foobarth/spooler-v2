<script lang="ts">
	// Server: the read-only environment settings, the update notice switch and
	// the setup helper that brings the first-run checklist back.
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { RotateCcw } from '@lucide/svelte';
	import { toast } from 'svelte-sonner';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import FeaturePanel from '#lib/spooler/FeaturePanel.svelte';
	import { setOnboardingDone } from '#lib/spooler/onboarding.js';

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

	async function runSetupAgain() {
		try {
			await setOnboardingDone(false);
			await goto(resolve('/'));
		} catch (e) {
			toast.error((e as Error).message);
		}
	}
</script>

<SettingsHeader title="Server" description="Settings fixed by the environment, and setup helpers." />

<div class="max-w-2xl space-y-6">
	<section class="space-y-2">
		<div class="flex items-baseline justify-between gap-3 px-1">
			<h2 class="text-muted-foreground text-xs font-medium tracking-wider uppercase">Environment (.env)</h2>
			<span class="text-muted-foreground text-xs">read-only here</span>
		</div>
		<Card.Root class="gap-0 py-0">
			<Card.Content class="py-4">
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

	<section class="space-y-2">
		<h2 class="text-muted-foreground px-1 text-xs font-medium tracking-wider uppercase">Updates</h2>
		<FeaturePanel keys={['update_check']} />
	</section>

	<section class="space-y-2">
		<h2 class="text-muted-foreground px-1 text-xs font-medium tracking-wider uppercase">Setup</h2>
		<Card.Root class="gap-0 py-0">
			<div class="flex items-center gap-3 px-4 py-3">
				<div class="min-w-0 flex-1">
					<div class="text-sm font-medium">Setup guide</div>
					<div class="text-muted-foreground text-xs">Show the first-run setup checklist on the dashboard again.</div>
				</div>
				<Button size="sm" variant="secondary" onclick={runSetupAgain}><RotateCcw />Run setup again</Button>
			</div>
		</Card.Root>
	</section>
</div>
