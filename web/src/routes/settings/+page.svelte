<script lang="ts">
	// Settings: the menu of every settings page.
	import * as Card from '#lib/components/ui/card/index.js';
	import { Sun, ChevronRight, KeyRound, Users, Printer, Zap, Bell, Archive, Plug, Code, ToggleLeft, Puzzle, FileSearch, HardDrive, RotateCcw } from '@lucide/svelte';
	import { goto } from '$app/navigation';
	import { toast } from 'svelte-sonner';
	import { setOnboardingDone } from '#lib/spooler/onboarding.js';
	import { resolve } from '$app/paths';
	import { live } from '#lib/spooler/live.svelte.js';
	import { canOpenSettings } from '#lib/spooler/settings-access.js';
	import { theme, type ThemeMode } from '#lib/spooler/theme.svelte.js';
	import * as Tabs from '#lib/components/ui/tabs/index.js';

	// Brings the first-run setup checklist (#376) back on the dashboard.
	async function runSetupAgain() {
		try {
			await setOnboardingDone(false);
			await goto(resolve('/'));
		} catch (e) {
			toast.error((e as Error).message);
		}
	}

	type Item = { icon: typeof Sun; label: string; href?: string; onclick?: () => void };
	const groups: { title: string; items: Item[] }[] = $derived([
		{ title: 'Account & access', items: [
			{ icon: KeyRound, label: 'Change password', href: resolve('/settings/password') },
			...(canOpenSettings('/settings/users', live.perms) ? [{ icon: Users, label: 'Users and roles', href: resolve('/settings/users') }] : [])
		] },
		{ title: 'Printers & alerts', items: [
			{ icon: Printer, label: 'Printers', href: resolve('/settings/printers') },
			...(live.enabled('webhook_buttons') && live.perms.includes('settings.manage') ? [{ icon: Zap, label: 'Webhook buttons', href: resolve('/settings/buttons') }] : []),
			...(live.enabled('notifications') ? [{ icon: Bell, label: 'Notifications', href: resolve('/settings/notifications') }] : [])
		] },
		{ title: 'System', items: [
			...(live.enabled('backup') && canOpenSettings('/settings/backup', live.perms) ? [{ icon: Archive, label: 'Backup', href: resolve('/settings/backup') }] : []),
			...(canOpenSettings('/settings/storage', live.perms) ? [{ icon: HardDrive, label: 'Storage', href: resolve('/settings/storage') }] : []),
			...(canOpenSettings('/settings/integrations', live.perms) ? [{ icon: Plug, label: 'Services and data', href: resolve('/settings/integrations') }] : []),
			...(canOpenSettings('/settings/plugins', live.perms) ? [{ icon: Puzzle, label: 'Plugins', href: resolve('/settings/plugins') }] : []),
			...(canOpenSettings('/settings/api', live.perms) ? [{ icon: Code, label: 'API access', href: resolve('/settings/api') }] : []),
			...(canOpenSettings('/settings/forensics', live.perms) ? [{ icon: FileSearch, label: 'Forensics', href: resolve('/settings/forensics') }] : []),
			{ icon: ToggleLeft, label: 'Features', href: resolve('/settings/features') },
			...(live.perms.includes('settings.manage') ? [{ icon: RotateCcw, label: 'Run setup again', onclick: runSetupAgain }] : [])
		] }
	]);
</script>

<svelte:head><title>Settings – Spooler</title></svelte:head>

<header class="mb-4 md:mb-6">
	<h1 class="text-xl font-semibold tracking-tight md:text-2xl">Settings</h1>
	<p class="text-muted-foreground text-sm">Your account, printers, alerts and the system.</p>
</header>

<div class="max-w-2xl space-y-6">
	{#each groups as g (g.title)}
		<section class="space-y-2">
			<h2 class="text-muted-foreground px-1 text-xs font-medium uppercase tracking-wider">{g.title}</h2>
			<Card.Root class="gap-0 divide-y py-0">
				{#each g.items as it (it.label)}
					{#if it.onclick}
						<button type="button" onclick={it.onclick} class="hover:bg-accent flex w-full cursor-pointer items-center gap-3 px-4 py-3 text-left text-sm first:rounded-t-xl last:rounded-b-xl">
							<it.icon class="text-muted-foreground size-4" /><span class="flex-1">{it.label}</span><ChevronRight class="text-muted-foreground size-4" />
						</button>
					{:else}
						<a href={it.href} class="hover:bg-accent flex items-center gap-3 px-4 py-3 text-sm first:rounded-t-xl last:rounded-b-xl">
							<it.icon class="text-muted-foreground size-4" /><span class="flex-1">{it.label}</span><ChevronRight class="text-muted-foreground size-4" />
						</a>
					{/if}
				{/each}
			</Card.Root>
		</section>
	{/each}
	<section class="space-y-2">
		<h2 class="text-muted-foreground px-1 text-xs font-medium uppercase tracking-wider">Appearance</h2>
		<Card.Root class="gap-0 py-0">
			<div class="flex flex-wrap items-center gap-3 px-4 py-3 text-sm">
				<Sun class="text-muted-foreground size-4" /><span class="flex-1">Theme</span>
				<Tabs.Root value={theme.mode} onValueChange={(v) => theme.set(v as ThemeMode)}>
					<Tabs.List aria-label="Theme">
						<Tabs.Trigger value="system">System</Tabs.Trigger>
						<Tabs.Trigger value="light">Light</Tabs.Trigger>
						<Tabs.Trigger value="dark">Dark</Tabs.Trigger>
					</Tabs.List>
				</Tabs.Root>
			</div>
		</Card.Root>
	</section>
</div>
