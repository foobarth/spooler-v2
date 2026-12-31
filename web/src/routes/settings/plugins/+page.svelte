<script lang="ts">
	// Settings → Plugins: the uniform transport catalog, then the installed
	// plugins' settings (drivers, features and transport settings such as
	// Telegram commands), plus refused plugin folders with why.
	import { onMount } from 'svelte';
	import { resolve } from '$app/paths';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import * as ToggleGroup from '#lib/components/ui/toggle-group/index.js';
	import { TriangleAlert } from '@lucide/svelte';
	import { toast } from 'svelte-sonner';
	import { ask } from '#lib/spooler/confirm.svelte.js';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import PluginInstall from '#lib/spooler/PluginInstall.svelte';
	import PluginSettings from '#lib/spooler/PluginSettings.svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import type { PluginView, RefusedPlugin } from '#lib/spooler/plugin-ui.js';
	import type { NotificationDestination, NotificationTransport } from '#lib/spooler/api-types.js';

	let plugins = $state<PluginView[] | null>(null);
	let refused = $state<RefusedPlugin[]>([]);
	let transports = $state<NotificationTransport[]>([]);
	let destinations = $state<NotificationDestination[]>([]);
	let failed = $state(false);
	let uploadEnabled = $state(true);
	let busy = $state<string | null>(null);
	let filter = $state<'all' | 'transports' | 'drivers' | 'others'>('all');
	const showSection = (key: 'transports' | 'drivers' | 'others') => filter === 'all' || filter === key;
	const canInstall = $derived(live.perms.includes('plugins.install') || !live.user);
	const canManageSettings = $derived(live.perms.includes('settings.manage'));
	const drivers = $derived((plugins ?? []).filter((p) => !!p.driver));
	const others = $derived((plugins ?? []).filter((p) => !p.driver));
	const telegramDestinations = $derived(destinations.filter((d) => d.transport === 'telegram'));
	// Core notification transports are switched on their feature flags.
	const CORE_FEATURES: Record<string, string> = { webpush: 'notify_webpush', mqtt: 'notify_mqtt' };

	async function toggleCore(t: NotificationTransport, enabled: boolean) {
		const key = CORE_FEATURES[t.key];
		if (!key) return;
		busy = t.key;
		try {
			const r = await fetch('/api/features', {
				method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ key, enabled })
			}).catch(() => null);
			const d = await r?.json().catch(() => ({}));
			if (!r?.ok) return void toast.error(d?.error || `Could not ${enabled ? 'enable' : 'disable'} ${t.label}`);
			live.applyFeatures(d.features);
			toast(`${t.label} notifications ${enabled ? 'enabled' : 'disabled'}`);
			await load();
		} finally {
			busy = null;
		}
	}

	async function load() {
		const [r, tr, dr] = await Promise.all([
			fetch('/api/plugins').catch(() => null),
			fetch('/api/transports').catch(() => null),
			fetch('/api/destinations').catch(() => null)
		]);
		const d = await r?.json().catch(() => null);
		if (!r?.ok || !d) return void (failed = true);
		failed = false;
		uploadEnabled = d.upload_enabled !== false;
		plugins = d.plugins ?? [];
		refused = d.refused ?? [];
		if (tr?.ok) transports = (await tr.json()).transports ?? [];
		if (dr?.ok) destinations = (await dr.json()).destinations ?? [];
		void live.loadPrinterTypes();
	}

	onMount(load);

	async function toggleTransport(t: NotificationTransport) {
		if (!t.plugin_id) return;
		busy = t.key;
		try {
			const next = !t.enabled;
			const r = await fetch(`/api/plugins/${encodeURIComponent(t.plugin_id)}`, {
				method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enabled: next })
			}).catch(() => null);
			const d = await r?.json().catch(() => ({}));
			if (!r?.ok) return void toast.error(d?.error || `Could not ${next ? 'enable' : 'disable'} ${t.label}`);
			toast(`${t.label} ${next ? 'enabled' : 'disabled'}`);
			await load();
		} finally {
			busy = null;
		}
	}

	async function setCommandsDestination(key: string) {
		busy = 'commands';
		try {
			const r = await fetch('/api/transports/telegram', {
				method: 'PATCH', headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ commands_destination_id: key || null })
			}).catch(() => null);
			const d = await r?.json().catch(() => ({}));
			if (!r?.ok) return void toast.error(d?.error || 'Could not set the Telegram commands destination');
			toast('Telegram commands destination saved');
			await load();
		} finally {
			busy = null;
		}
	}

	async function removeRefused(r: RefusedPlugin) {
		if (!(await ask({
			title: `Remove the folder “${r.directory}”?`,
			description: 'It was refused and never loaded. Its folder and files will be deleted.',
			action: 'Remove folder', destructive: true
		}))) return;
		const res = await fetch(`/api/plugins/${encodeURIComponent(r.directory)}`, { method: 'DELETE' }).catch(() => null);
		const d = await res?.json().catch(() => null);
		if (!res?.ok) return void toast.error(String(d?.error ?? 'Could not remove the folder'));
		toast.success(`${r.directory} removed`);
		load();
	}
</script>

<SettingsHeader title="Plugins" description="Transports only send messages; destinations are configured under Notifications or Shared destinations." />

<div class="max-w-2xl space-y-6">
	{#if canInstall}<PluginInstall enabled={uploadEnabled} oninstalled={load} />{/if}

	{#if failed}
		<p class="text-danger text-sm" role="alert">Could not load the plugins.</p>
	{:else if plugins === null}
		<p class="text-muted-foreground text-sm">Loading…</p>
	{:else}
		{#if transports.length || drivers.length || others.length}
			<ToggleGroup.Root type="single" variant="outline" size="sm" value={filter}
				onValueChange={(v) => v && (filter = v as typeof filter)} aria-label="Plugin categories" class="h-auto max-w-full flex-wrap">
				<ToggleGroup.Item value="all">All</ToggleGroup.Item>
				<ToggleGroup.Item value="transports" disabled={!transports.length}>Transports {transports.length}</ToggleGroup.Item>
				<ToggleGroup.Item value="drivers" disabled={!drivers.length}>Printer drivers {drivers.length}</ToggleGroup.Item>
				<ToggleGroup.Item value="others" disabled={!others.length}>Other plugins {others.length}</ToggleGroup.Item>
			</ToggleGroup.Root>
		{/if}

		{#if showSection('transports') && transports.length}
		<section class="space-y-2">
			<div class="flex items-baseline justify-between gap-3 px-1">
				<h2 class="text-muted-foreground text-xs font-medium tracking-wider uppercase">Transports</h2>
				<span class="text-muted-foreground text-xs">{transports.length} transport{transports.length === 1 ? '' : 's'}</span>
			</div>
			<p class="text-muted-foreground px-1 text-xs">Every transport Spooler supports, built in and plugins alike. A transport only says where it can send; it has no destinations or events of its own.</p>
			<Card.Root class="gap-0 divide-y py-0">
				{#each transports as t (t.key)}
					<div class="space-y-2 px-4 py-3">
						<div class="flex flex-wrap items-center gap-3">
							<div class="min-w-0 flex-1">
								<div class="flex flex-wrap items-center gap-2">
									<span class="text-sm font-medium">{t.label}</span>
									{#if t.source === 'core'}<Badge variant="secondary">Built in</Badge>{/if}
									{#if t.key === 'webpush'}<span class="text-muted-foreground text-xs">Personal devices only</span>{/if}
								</div>
								<div class="text-muted-foreground text-xs">
									{#if t.source === 'core'}{t.help}
									{:else}{t.plugin_id} · {t.version} · {t.supports_image ? 'text + picture' : 'text only'}{/if}
								</div>
							</div>
							{#if t.source === 'core'}
								<span class="text-xs {t.enabled ? 'text-success' : 'text-muted-foreground'}">{t.enabled ? 'Enabled' : 'Off'}</span>
								{#if canManageSettings && CORE_FEATURES[t.key]}
									<Switch checked={t.enabled} disabled={busy !== null} aria-label="{t.label} notifications" onCheckedChange={(v) => toggleCore(t, v)} />
								{/if}
								{#if t.key === 'mqtt'}
									<Button size="sm" variant="secondary" href={resolve('/settings/mqtt')}>Open MQTT</Button>
								{/if}
							{:else}
								<span class="text-xs {t.enabled ? 'text-success' : 'text-muted-foreground'}">{t.enabled ? (t.active ? 'Enabled' : 'Stopped') : 'Disabled'}</span>
								{#if canInstall}
									<Button size="sm" variant={t.enabled ? 'secondary' : 'default'} disabled={busy !== null} onclick={() => toggleTransport(t)}>
										{busy === t.key ? 'Working…' : t.enabled ? 'Disable' : 'Enable'}
									</Button>
								{/if}
							{/if}
						</div>
						{#if t.key === 'telegram' && t.enabled && canManageSettings}
							<div class="flex flex-wrap items-center gap-2">
								<label for="telegram-commands-destination" class="text-muted-foreground text-xs">Commands destination</label>
								<select id="telegram-commands-destination" class="border-input bg-background h-8 min-w-0 max-w-full rounded-md border px-2 text-xs"
									value={t.commands_destination_id ?? ''} disabled={busy !== null}
									onchange={(e) => setCommandsDestination(e.currentTarget.value)}>
									<option value="">Choose a shared Telegram destination…</option>
									{#each telegramDestinations as d (d.id)}<option value={d.id}>{d.name}</option>{/each}
								</select>
								{#if !telegramDestinations.length}<a class="text-xs underline" href={resolve('/settings/shared-destinations')}>Add a shared Telegram destination</a>{/if}
							</div>
							{#if !t.commands_destination_id}<p class="text-warning text-xs">Choose a Telegram destination for commands.</p>{/if}
						{/if}
					</div>
				{/each}
			</Card.Root>
		</section>

		{/if}

		{#if showSection('drivers') && drivers.length}
			<section class="space-y-2">
				<div class="flex items-baseline justify-between gap-3 px-1">
					<h2 class="text-muted-foreground text-xs font-medium tracking-wider uppercase">Printer drivers</h2>
					<span class="text-muted-foreground text-xs">{drivers.length} driver{drivers.length === 1 ? '' : 's'}</span>
				</div>
				<Card.Root class="gap-0 divide-y py-0">
					{#each drivers as _, i (drivers[i].id)}
						<PluginSettings bind:view={drivers[i]} onremoved={load} onchanged={load} />
					{/each}
				</Card.Root>
			</section>
		{/if}

		{#if showSection('others') && others.length}
			<section class="space-y-2">
				<div class="flex items-baseline justify-between gap-3 px-1">
					<h2 class="text-muted-foreground text-xs font-medium tracking-wider uppercase">Other plugins</h2>
					<span class="text-muted-foreground text-xs">{others.length} plugin{others.length === 1 ? '' : 's'}</span>
				</div>
				<Card.Root class="gap-0 divide-y py-0">
					{#each others as _, i (others[i].id)}
						<PluginSettings bind:view={others[i]} onremoved={load} onchanged={load} />
					{/each}
				</Card.Root>
			</section>
		{/if}

		{#if !plugins.length && !refused.length}
			<Card.Root><Card.Content><p class="text-muted-foreground text-sm">No plugins are installed. A plugin is a folder in the plugins directory; see <a class="underline" href="https://spooler-v2.github.io/guide/plugins/" target="_blank" rel="noopener">Writing a plugin</a> in the guide.</p></Card.Content></Card.Root>
		{/if}

		{#if refused.length}
			<section class="space-y-2">
				<h2 class="text-muted-foreground px-1 text-xs font-medium uppercase tracking-wider">Not loaded</h2>
				<Card.Root class="gap-0 divide-y py-0">
					{#each refused as r (r.directory)}
						<div class="flex items-start gap-3 px-4 py-3 text-sm">
							<TriangleAlert class="text-warning mt-0.5 size-4 shrink-0" aria-hidden="true" />
							<div class="min-w-0 flex-1"><div class="font-medium break-words">{r.directory}</div><div class="text-muted-foreground break-words">{r.error}</div></div>
							{#if canInstall}<Button size="sm" variant="secondary" onclick={() => removeRefused(r)}>Remove folder</Button>{/if}
						</div>
					{/each}
				</Card.Root>
			</section>
		{/if}
	{/if}
</div>
