<script lang="ts">
	// A settings page whose API the user may not use says so, instead of loading and getting 403s.
	// Wide screens get the section menu beside the page; phones/tablets keep the list -> detail flow.
	import type { LayoutProps } from './$types';
	import { page } from '$app/state';
	import { resolve } from '$app/paths';
	import { Lock, ToggleLeft } from '@lucide/svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import { settingsBlock } from '#lib/spooler/settings-access.js';
	import SettingsNav from '#lib/spooler/SettingsNav.svelte';

	let { children }: LayoutProps = $props();
	const blocked = $derived(settingsBlock(page.url.pathname, live.perms, (key) => live.enabled(key)));
</script>

{#if !live.permsKnown}
	<!-- the permissions are on their way: asking the server now would only earn a 403 -->
{:else if !blocked}
	<div class="mx-auto flex w-full max-w-6xl flex-col gap-4 lg:flex-row lg:items-start lg:gap-8">
		<aside class="hidden lg:sticky lg:top-6 lg:block lg:w-52 lg:shrink-0">
			<SettingsNav variant="sidebar" />
		</aside>
		<div class="min-w-0 flex-1">
			{@render children()}
		</div>
	</div>
{:else if blocked === 'feature'}
	<div class="mx-auto max-w-md space-y-3 py-16 text-center" role="status">
		<ToggleLeft class="text-muted-foreground mx-auto size-8" aria-hidden="true" />
		<h1 class="text-lg font-semibold">This feature is turned off</h1>
		{#if live.perms.includes('settings.manage')}
			<p class="text-muted-foreground text-sm">Turn it on under Settings → Features to use this page.</p>
			<a href={resolve('/settings/features')} class="text-sm underline underline-offset-4">Open Features</a>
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
