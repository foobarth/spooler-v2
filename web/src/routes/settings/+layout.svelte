<script lang="ts">
	// A settings page whose API the user may not use says so, instead of loading and getting 403s.
	// Wide screens get the section menu beside the page; phones/tablets keep the list -> detail flow.
	import { onMount } from 'svelte';
	import type { LayoutProps } from './$types';
	import { page } from '$app/state';
	import { resolve } from '$app/paths';
	import { Lock, ToggleLeft, TriangleAlert } from '@lucide/svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import { settingsBlock, settingsFeature } from '#lib/spooler/settings-access.js';
	import SettingsNav from '#lib/spooler/SettingsNav.svelte';
	import FeaturePanel from '#lib/spooler/FeaturePanel.svelte';

	let { children }: LayoutProps = $props();
	const blocked = $derived(settingsBlock(page.url.pathname, live.perms, (key) => live.enabled(key)));
	const featureKey = $derived(settingsFeature(page.url.pathname));
	let loginOff = $state(false);
	const canManage = $derived(live.perms.includes('settings.manage'));

	onMount(async () => {
		const r = await fetch('/api/security-status').catch(() => null);
		if (r?.ok) loginOff = (await r.json()).auth_enabled === false;
	});
</script>

{#snippet loginNotice()}
	{#if loginOff && canManage}
		<p class="flex max-w-2xl gap-2 rounded-lg border border-warning/40 bg-warning/10 p-3 text-left text-sm text-warning">
			<TriangleAlert class="size-4 shrink-0" />Login is switched off (AUTH_ENABLED=false). Anyone on your network can use Spooler, so features that act on the printers are locked off.
		</p>
	{/if}
{/snippet}

{#if !live.permsKnown}
	<!-- the permissions are on their way: asking the server now would only earn a 403 -->
{:else if !blocked}
	<div class="mx-auto flex w-full max-w-6xl flex-col gap-4 lg:flex-row lg:items-start lg:gap-8">
		<aside class="hidden lg:sticky lg:top-6 lg:block lg:w-52 lg:shrink-0">
			<SettingsNav variant="sidebar" />
		</aside>
		<div class="min-w-0 flex-1 space-y-4">
			{@render loginNotice()}
			{@render children()}
		</div>
	</div>
{:else if blocked === 'feature'}
	<div class="mx-auto max-w-md space-y-4 py-16 text-center" role="status">
		{@render loginNotice()}
		<ToggleLeft class="text-muted-foreground mx-auto size-8" aria-hidden="true" />
		<h1 class="text-lg font-semibold">This feature is turned off</h1>
		{#if live.perms.includes('settings.manage') && featureKey}
			<p class="text-muted-foreground text-sm">Turn it on to use this page.</p>
			<div class="text-left"><FeaturePanel keys={[featureKey]} /></div>
		{:else}
			<p class="text-muted-foreground text-sm">Ask an admin to turn it on if you need it.</p>
			<a href={resolve('/settings')} class="text-sm underline underline-offset-4">Back to settings</a>
		{/if}
	</div>
{:else}
	<div class="mx-auto max-w-md space-y-3 py-16 text-center" role="alert">
		<Lock class="text-muted-foreground mx-auto size-8" aria-hidden="true" />
		<h1 class="text-lg font-semibold">You don't have access to this page</h1>
		<p class="text-muted-foreground text-sm">Ask an admin if you need it.</p>
		<a href={resolve('/settings')} class="text-sm underline underline-offset-4">Back to settings</a>
	</div>
{/if}
