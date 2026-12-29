<script lang="ts">
	// Settings: the grouped list on phones/tablets, and a quiet overview beside
	// the section menu on wide screens.
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { ChevronRight, RotateCcw } from '@lucide/svelte';
	import { goto } from '$app/navigation';
	import { toast } from 'svelte-sonner';
	import { setOnboardingDone } from '#lib/spooler/onboarding.js';
	import { resolve } from '$app/paths';
	import { live } from '#lib/spooler/live.svelte.js';
	import SettingsNav from '#lib/spooler/SettingsNav.svelte';

	// Brings the first-run setup checklist (#376) back on the dashboard.
	async function runSetupAgain() {
		try {
			await setOnboardingDone(false);
			await goto(resolve('/'));
		} catch (e) {
			toast.error((e as Error).message);
		}
	}
</script>

<svelte:head><title>Settings – Spooler</title></svelte:head>

<div class="mx-auto max-w-2xl lg:hidden">
	<header class="mb-4">
		<h1 class="text-xl font-semibold tracking-tight">Settings</h1>
		<p class="text-muted-foreground text-sm">Your account, printers, integrations and system.</p>
	</header>
	<SettingsNav variant="list" />
	{#if live.perms.includes('settings.manage')}
		<section class="mt-6 space-y-2">
			<h2 class="text-muted-foreground px-1 text-xs font-medium tracking-wider uppercase">Setup</h2>
			<Card.Root class="gap-0 py-0">
				<button type="button" onclick={runSetupAgain} class="hover:bg-accent flex w-full cursor-pointer items-center gap-3 rounded-xl px-4 py-3 text-left text-sm">
					<RotateCcw class="text-muted-foreground size-4" /><span class="flex-1">Run setup again</span><ChevronRight class="text-muted-foreground size-4" />
				</button>
			</Card.Root>
		</section>
	{/if}
</div>

<div class="hidden max-w-2xl lg:block">
	<header class="mb-4">
		<h1 class="text-xl font-semibold tracking-tight">Settings</h1>
		<p class="text-muted-foreground text-sm">Choose a section from the menu to change your settings.</p>
	</header>
	{#if live.perms.includes('settings.manage')}
		<Card.Root class="text-left">
			<Card.Content class="flex items-center gap-3">
				<div class="min-w-0 flex-1">
					<div class="font-medium">Setup guide</div>
					<div class="text-muted-foreground text-xs">Show the first-run checklist on the dashboard again.</div>
				</div>
				<Button size="sm" variant="secondary" onclick={runSetupAgain}><RotateCcw />Run setup again</Button>
			</Card.Content>
		</Card.Root>
	{/if}
</div>
