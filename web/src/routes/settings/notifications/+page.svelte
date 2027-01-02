<script lang="ts">
	// Notifications: a person's own destinations (browser push devices and
	// personal destinations), their personal event choices, and plugin templates.
	import { onMount, tick } from 'svelte';
	import { resolve } from '$app/paths';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { ChevronRight, Plus, LoaderCircle } from '@lucide/svelte';
	import { toast } from 'svelte-sonner';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import FeaturePanel from '#lib/spooler/FeaturePanel.svelte';
	import DestinationCard from '#lib/spooler/DestinationCard.svelte';
	import DestinationAddDialog from '#lib/spooler/DestinationAddDialog.svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import { subscribePush, unsubscribePush, currentDeviceId } from '#lib/spooler/push.js';
	import { ask } from '#lib/spooler/confirm.svelte.js';
	import { consentedPluginCount, normalizePluginNotifications, userNotificationEvents, type PluginNotify } from '#lib/spooler/plugin-notify.js';
	import { canConfigureOwnChannels, canManageSharedChannels } from '#lib/spooler/notification-channels.js';
	import { notificationLimits } from '#lib/spooler/notification-limits.js';
	import { EVENT_GROUPS, EVENT_PRESETS, applyPreset, presetDescription, presetOf, type EventPreset, type NotifyEvent } from '#lib/spooler/notify-events.js';
	import type { MeProfile, NotificationDestination, NotificationTransport } from '#lib/spooler/api-types.js';

	type Setting = { enabled: boolean };
	const GROUPS = EVENT_GROUPS;

	const admin = $derived(canManageSharedChannels(live.perms));
	const canOwn = $derived(canConfigureOwnChannels(live.perms));
	let meUser = $state('');
	const ownChannels = $derived(canOwn && meUser !== '');
	const allowed = (e: NotifyEvent) => !e.perm || live.perms.includes(e.perm);
	const visibleGroups = $derived(GROUPS.map((g) => ({ ...g, events: g.events.filter(allowed) })).filter((g) => g.events.length));

	let loading = $state(true);
	let eventsBusy = $state(false);
	let consentRev = $state<Record<string, number>>({});
	let allowBusy = $state(false);
	let ceilingBusy = $state(false);
	let notificationsFailed = $state(false);
	let testingPush = $state(false);
	let s = $state<Record<string, Setting>>({});
	let pluginNotifications = $state<PluginNotify[]>([]);
	const consentCount = $derived(consentedPluginCount(pluginNotifications));
	let ceiling = $state<string | number>('');
	let savedCeiling = $state<string | number>('');
	const ceilingDirty = $derived(String(ceiling) !== String(savedCeiling));
	let allowLocal = $state<boolean | null>(null);
	let devices = $state<MeProfile['devices']>([]);
	let thisDevice = $state<string | null>(null);
	let destinations = $state<NotificationDestination[]>([]);
	let transports = $state<NotificationTransport[]>([]);
	let addOpen = $state(false);
	let previewEvents = $state(false);
	let presetRow = $state<HTMLElement | null>(null);
	let openGroups = $state<Record<string, boolean>>({ [GROUPS[0].key]: true });

	const myOn = $derived(devices.length + destinations.filter((d) => d.active).length);
	const showMine = $derived(ownChannels || destinations.length > 0 || live.enabled('notify_webpush') || devices.length > 0);
	const hasDestinations = $derived(devices.length > 0 || destinations.length > 0);
	const hideEvents = $derived(meUser !== '' && !hasDestinations && !previewEvents);

	function fill(events: Record<string, boolean>) {
		const out: Record<string, Setting> = {};
		for (const g of GROUPS) for (const e of g.events) out[e.key] = { enabled: !!events[e.key] };
		s = out;
	}

	async function loadDestinations() {
		const r = await fetch('/api/my-destinations').catch(() => null);
		const d = await r?.json().catch(() => null);
		if (r?.ok && d) destinations = d.destinations ?? [];
	}

	async function load(showLoading = true) {
		if (showLoading) loading = true;
		notificationsFailed = false;
		const [nr, mr] = await Promise.all([
			fetch('/api/my-notifications').catch(() => null),
			fetch('/api/me').catch(() => null)
		]);
		const nd = nr?.ok ? await nr.json().catch(() => null) : null;
		if (!nd) notificationsFailed = true;
		else {
			setPluginNotifications(nd.plugin_notifications);
			fill(nd.events ?? {});
		}
		const md = mr?.ok ? await mr.json().catch(() => null) : null;
		meUser = String(md?.user ?? live.user ?? '');
		devices = md?.devices ?? [];
		if (canOwn && meUser !== '') {
			const [tr, dr] = await Promise.all([
				fetch('/api/transports').catch(() => null),
				fetch('/api/my-destinations').catch(() => null)
			]);
			if (tr?.ok) transports = (await tr.json()).transports ?? [];
			if (dr?.ok) destinations = (await dr.json()).destinations ?? [];
		} else {
			transports = [];
			destinations = [];
		}
		if (admin && (ceiling === '' || allowLocal === null)) {
			const ir = await fetch('/api/integrations').catch(() => null);
			if (ir?.ok) {
				const limits = notificationLimits(((await ir.json()).fields ?? []) as { key: string; value?: unknown }[]);
				if (limits.ceiling !== '' && !ceilingBusy) { ceiling = limits.ceiling; savedCeiling = limits.ceiling; }
				if (limits.allowLocal !== null && !allowBusy) allowLocal = limits.allowLocal;
			}
		}
		await currentDeviceId().then((id) => (thisDevice = id));
		loading = false;
	}
	onMount(load);

	function setPluginNotifications(raw: unknown) {
		pluginNotifications = normalizePluginNotifications(raw);
	}

	async function refreshPlugins() {
		const r = await fetch('/api/my-notifications').catch(() => null);
		const d = r?.ok ? await r.json().catch(() => ({})) : {};
		setPluginNotifications(d.plugin_notifications);
	}

	const addedDate = (ts?: number | string) => {
		if (!ts) return '';
		const d = typeof ts === 'number' ? new Date(ts * 1000) : new Date(ts);
		return isNaN(+d) ? '' : d.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
	};
	async function refreshDevices() {
		const mr = await fetch('/api/me').catch(() => null);
		if (mr?.ok) devices = (await mr.json().catch(() => ({})))?.devices ?? [];
	}
	async function removeDevice(dev: MeProfile['devices'][number]) {
		if (!(await ask({ title: `Stop push notifications to ${dev.name}?`, action: 'Remove', destructive: true }))) return;
		const r = await fetch('/api/me/devices/' + encodeURIComponent(dev.id), { method: 'DELETE' }).catch(() => null);
		if (!r?.ok) return toast.error('Could not remove the device');
		toast('Device removed');
		await refreshDevices();
	}

	async function testPush() {
		testingPush = true;
		try {
			if (!('Notification' in window) || (await Notification.requestPermission()) !== 'granted') {
				return void toast.error('Allow notifications in browser settings first');
			}
			const pushResult = await subscribePush();
			if (!pushResult.subscription) return void toast.error(pushResult.error || 'Could not register push subscription');
			const r = await fetch('/api/push-test', { method: 'POST' }).catch(() => null);
			const d = await r?.json().catch(() => ({}));
			if (r?.ok) {
				toast('Test notification sent — check your device');
				await refreshDevices();
			} else toast.error(d?.error || 'Failed to send test notification');
		} finally {
			testingPush = false;
		}
	}

	async function setConsent(p: PluginNotify, enabled: boolean) {
		if (eventsBusy) return;
		eventsBusy = true;
		try {
			const r = await fetch(`/api/plugins/${encodeURIComponent(p.id)}/notify`, {
				method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enabled })
			}).catch(() => null);
			const d = await r?.json().catch(() => ({}));
			if (!r?.ok) {
				consentRev[p.id] = (consentRev[p.id] ?? 0) + 1;
				return toast.error(d?.error || 'Could not update plugin notifications');
			}
			await refreshPlugins();
			toast(enabled ? `${p.name} notifications enabled` : `${p.name} notifications disabled`);
		} finally {
			eventsBusy = false;
		}
	}

	const onCount = (evs: NotifyEvent[]) => `${evs.filter((e) => s[e.key]?.enabled).length} of ${evs.length} on`;
	const groupActive = (evs: NotifyEvent[]) => evs.some((e) => s[e.key]?.enabled);
	const allEvents = $derived(visibleGroups.flatMap((g) => g.events));
	const eventKeys = $derived(allEvents.map((e) => e.key));
	const pluginEvents = $derived(pluginNotifications.flatMap((p) => p.templates));
	const totalOn = $derived(allEvents.filter((e) => s[e.key]?.enabled).length);
	const preset = $derived(presetOf(s, eventKeys, pluginEvents));

	function cloneSettings(v: Record<string, Setting>): Record<string, Setting> {
		return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, { ...x }]));
	}
	function clonePlugins(v: PluginNotify[]): PluginNotify[] {
		return v.map((p) => ({ ...p, templates: p.templates.map((t) => ({ ...t })) }));
	}
	function eventsBody(settings: Record<string, Setting>, plugins: PluginNotify[]) {
		const core = Object.fromEntries(Object.entries(settings).map(([k, v]) => [k, !!v.enabled]));
		if (meUser === '') {
			return Object.fromEntries([
				...Object.entries(core).map(([k, on]) => [k, { enabled: on }]),
				...plugins.flatMap((p) => p.templates.map((t) => [t.event, { enabled: !!t.enabled }]))
			]);
		}
		return userNotificationEvents(core, plugins);
	}
	async function syncPush(anyOn: boolean) {
		if (!(live.enabled('notify_webpush') && 'Notification' in window)) return;
		if (anyOn) {
			if ((await Notification.requestPermission()) !== 'granted') toast('Browser notifications are blocked — other destinations still work');
			else {
				const pushResult = await subscribePush();
				if (!pushResult.subscription) toast(pushResult.error || 'Push subscription failed — browser notifications may not arrive when the app is closed');
			}
		} else await unsubscribePush();
	}
	async function persistEvents(settings: Record<string, Setting>, plugins: PluginNotify[]): Promise<string | null> {
		const url = meUser === '' ? '/api/shared-notifications' : '/api/my-notifications';
		const r = await fetch(url, {
			method: 'POST', headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify({ events: eventsBody(settings, plugins) })
		}).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		if (!r?.ok) return d?.error || 'Could not save notification settings';
		if (meUser !== '') await syncPush(Object.values(settings).some((v) => v.enabled));
		return null;
	}
	async function setEvent(e: NotifyEvent, enabled: boolean) {
		if (eventsBusy || notificationsFailed) return;
		const previous = cloneSettings(s);
		const next = cloneSettings(s);
		next[e.key] = { enabled };
		s = next;
		eventsBusy = true;
		try {
			const error = await persistEvents(next, pluginNotifications);
			if (error) {
				s = previous;
				toast.error(error);
			}
		} finally {
			eventsBusy = false;
		}
	}
	async function setTemplate(eventKey: string, enabled: boolean) {
		if (eventsBusy || notificationsFailed) return;
		const previous = clonePlugins(pluginNotifications);
		const next = clonePlugins(pluginNotifications).map((p) => ({
			...p, templates: p.templates.map((t) => (t.event === eventKey ? { ...t, enabled } : t))
		}));
		pluginNotifications = next;
		eventsBusy = true;
		try {
			const error = await persistEvents(s, next);
			if (error) {
				pluginNotifications = previous;
				toast.error(error);
			}
		} finally {
			eventsBusy = false;
		}
	}
	async function usePreset(p: EventPreset) {
		if (eventsBusy || notificationsFailed) return;
		const previousS = cloneSettings(s);
		const previousPlugins = clonePlugins(pluginNotifications);
		const nextS = cloneSettings(s);
		const nextPlugins = clonePlugins(pluginNotifications);
		applyPreset(nextS, eventKeys, p, nextPlugins.flatMap((x) => x.templates));
		s = nextS;
		pluginNotifications = nextPlugins;
		eventsBusy = true;
		try {
			const error = await persistEvents(nextS, nextPlugins);
			if (error) {
				s = previousS;
				pluginNotifications = previousPlugins;
				toast.error(error);
			}
		} finally {
			eventsBusy = false;
		}
	}
	// The button that was pressed goes away, so keyboard focus moves to the first preset.
	async function showEvents() {
		previewEvents = true;
		await tick();
		presetRow?.querySelector('button')?.focus();
	}
	function chooseEvents() {
		openGroups = Object.fromEntries(GROUPS.map((g) => [g.key, true]));
	}
	function toggleGroup(key: string) {
		openGroups = { ...openGroups, [key]: !(openGroups[key] ?? false) };
	}

	async function saveAllowLocal(next: boolean) {
		if (allowBusy) return;
		const previous = allowLocal;
		allowLocal = next;
		allowBusy = true;
		try {
			const r = await fetch('/api/integrations', {
				method: 'PATCH', headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ values: { 'notify.allow_local_urls': next } })
			}).catch(() => null);
			const d = await r?.json().catch(() => ({}));
			if (!r?.ok) {
				allowLocal = previous;
				toast.error(d?.error || 'Could not save the notification limits');
			}
		} finally {
			allowBusy = false;
		}
	}
	async function saveCeiling() {
		if (ceilingBusy) return;
		const text = String(ceiling).trim();
		if (!text || !Number.isFinite(Number(text)) || Number(text) < 1) {
			return void toast.error('Enter a number of at least 1');
		}
		ceilingBusy = true;
		try {
			const r = await fetch('/api/integrations', {
				method: 'PATCH', headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ values: { 'notify.plugin_per_hour': Number(text) } })
			}).catch(() => null);
			const d = await r?.json().catch(() => ({}));
			if (!r?.ok) {
				toast.error(d?.error || 'Could not save the notification limits');
			} else {
				ceiling = text;
				savedCeiling = text;
			}
		} finally {
			ceilingBusy = false;
		}
	}
</script>

<SettingsHeader title="Notifications" description="Your destinations and the events you hear about.">
	{#snippet actions()}
		{#if ownChannels}
			<Button aria-label="Add destination" onclick={() => (addOpen = true)}><Plus /><span class="hidden sm:inline">Add destination</span></Button>
		{/if}
	{/snippet}
</SettingsHeader>

{#if loading}
	<p class="text-muted-foreground flex items-center gap-2 text-sm"><LoaderCircle class="size-4 animate-spin" />Loading…</p>
{:else}
	<div class="max-w-2xl space-y-6">
		<FeaturePanel keys={['notifications']} />

		{#if showMine}
			<section class="space-y-2">
				<div class="flex items-baseline justify-between gap-3 px-1">
					<h2 class="text-muted-foreground text-xs font-medium tracking-wider uppercase">My destinations</h2>
					<span class="text-muted-foreground text-xs">{myOn ? `${myOn} on` : 'None on'}</span>
				</div>
				{#if !hasDestinations}
					<Card.Root class="gap-0 py-0">
						<Card.Content class="space-y-3 py-4">
							<div>
								<div class="text-sm font-medium">Choose where your notifications go</div>
								<p class="text-muted-foreground mt-0.5 text-xs">Add a personal destination or turn on browser push on this device. Your event choices apply to all of them.</p>
							</div>
							<div class="flex flex-wrap gap-2">
								{#if ownChannels}<Button size="sm" onclick={() => (addOpen = true)}><Plus />Add your first destination</Button>{/if}
								{#if live.enabled('notify_webpush')}<Button size="sm" variant="secondary" disabled={testingPush} onclick={testPush}>{testingPush ? 'Sending…' : 'Send push test'}</Button>{/if}
							</div>
						</Card.Content>
					</Card.Root>
				{:else}
					<p class="text-muted-foreground px-1 text-xs">Your own destinations. Each keeps its own credentials; add as many as you like.</p>
					{#if live.enabled('notify_webpush') || devices.length}
						<Card.Root class="gap-0 divide-y py-0">
							{#each devices as dev (dev.id)}
								<div class="flex items-center gap-3 px-4 py-3 text-sm">
									<div class="min-w-0 flex-1">
										<div class="font-medium">{dev.name}{dev.id === thisDevice ? ' · this device' : ''}</div>
										{#if dev.added}<div class="text-muted-foreground text-xs">Added {addedDate(dev.added)}</div>{/if}
									</div>
									<Button size="sm" variant="secondary" onclick={() => removeDevice(dev)}>Remove</Button>
								</div>
							{:else}
								<p class="text-muted-foreground px-4 py-3 text-sm">No devices get push notifications for you yet.</p>
							{/each}
						</Card.Root>
						{#if live.enabled('notify_webpush')}
							<div class="flex justify-end">
								<Button size="sm" variant="secondary" disabled={testingPush} onclick={testPush}>{testingPush ? 'Sending…' : 'Send push test'}</Button>
							</div>
						{/if}
					{/if}
					{#if ownChannels && destinations.length}
						<div class="space-y-3">
							{#each destinations as d (d.id)}
								<DestinationCard destination={d} onchanged={loadDestinations} />
							{/each}
						</div>
					{:else if ownChannels}
						<p class="text-muted-foreground px-1 text-xs">No personal destinations yet. Use Add destination to send notifications to ntfy, Telegram, Discord, a webhook or another enabled transport.</p>
					{/if}
				{/if}
			</section>
		{/if}

		<section class="space-y-4">
			<div class="flex items-baseline justify-between gap-3 px-1">
				<h2 class="text-muted-foreground text-xs font-medium tracking-wider uppercase">Events</h2>
				<span class="text-muted-foreground text-xs">{totalOn} of {allEvents.length} on</span>
			</div>
			<p class="text-muted-foreground px-1 text-xs">
				{#if meUser === ''}Login is off, so these are the shared notification events.
				{:else}These events apply to all of your destinations.{/if}
				{#if admin} Shared destinations have their own events under <a class="underline" href={resolve('/settings/shared-destinations')}>Shared destinations</a>.{/if}
			</p>
			{#if notificationsFailed}
				<Card.Root><Card.Content><p class="text-danger text-sm" role="alert">Could not load your notification choices. Reload the page to try again.</p></Card.Content></Card.Root>
			{:else if hideEvents}
				<Card.Root><Card.Content class="space-y-2 py-4">
					<p class="text-sm font-medium">{ownChannels || live.enabled('notify_webpush') ? 'Choose events once you have a destination' : 'No destinations are set up for your account'}</p>
					<p class="text-muted-foreground text-xs">
						{#if ownChannels || live.enabled('notify_webpush')}Your event choices apply to every personal device and destination. Add one above, or preview the events now.
						{:else}Ask an admin to switch on a transport or give you permission to add a destination. You can still preview the events.{/if}
					</p>
					<Button size="sm" variant="secondary" onclick={showEvents}>Preview events</Button>
				</Card.Content></Card.Root>
			{:else}
				<div bind:this={presetRow} class="flex flex-wrap items-center gap-x-2 gap-y-2">
					<span class="text-xs font-medium">Start from</span>
					{#each EVENT_PRESETS as p (p.key)}
						<Button type="button" size="sm" variant={preset === p.key ? 'default' : 'secondary'} aria-pressed={preset === p.key} disabled={eventsBusy} onclick={() => usePreset(p.key)}>{p.label}</Button>
					{/each}
					<Button type="button" size="sm" variant={preset === 'custom' ? 'default' : 'secondary'} aria-pressed={preset === 'custom'} onclick={chooseEvents}>Choose events</Button>
				</div>
				<p class="text-muted-foreground px-1 text-xs">{presetDescription(preset, allEvents, pluginEvents.length > 0)}</p>
				{#each visibleGroups as g (g.key)}
					{@const open = openGroups[g.key] ?? false}
					<div class="space-y-1.5">
						<div class="flex items-baseline justify-between gap-3 px-1">
							<h3 class="text-sm font-semibold">
								<button type="button" class="flex items-center gap-1.5 text-left" aria-expanded={open} onclick={() => toggleGroup(g.key)}>
									<ChevronRight class="text-muted-foreground size-4 transition-transform {open ? 'rotate-90' : ''}" aria-hidden="true" />{g.title}
								</button>
							</h3>
							<span class={groupActive(g.events) ? 'text-foreground text-xs font-medium' : 'text-muted-foreground text-xs'}>{onCount(g.events)}</span>
						</div>
						{#if open}
							<Card.Root class="gap-0 divide-y py-0">
								{#each g.events as e (e.key)}
									<div class="flex items-center gap-4 px-4 py-3">
										<div class="min-w-0 flex-1">
											<div class="text-sm font-medium">{e.label}</div>
											<div class="text-muted-foreground text-xs">{e.desc}</div>
										</div>
										<Switch checked={s[e.key]?.enabled ?? false} disabled={eventsBusy} aria-label={e.label} onCheckedChange={(v) => setEvent(e, v)} />
									</div>
								{/each}
							</Card.Root>
						{/if}
					</div>
				{/each}
			{/if}
		</section>

		{#if admin}
			<section class="space-y-2">
				<div class="flex items-baseline justify-between gap-3 px-1">
					<h2 class="text-muted-foreground text-xs font-medium tracking-wider uppercase">Admin</h2>
				</div>
				<Card.Root class="gap-0 divide-y py-0">
					<div class="flex flex-wrap items-center gap-3 px-4 py-3">
						<div class="min-w-0 flex-1">
							<Label for="plugin-ceiling" class="text-sm font-medium">Maximum per plugin per hour</Label>
							<div class="text-muted-foreground text-xs">Caps notifications from any one plugin. Default 60.</div>
						</div>
						<div class="flex items-center gap-2">
							<Input id="plugin-ceiling" type="number" min={1} class="h-8 w-24" value={ceiling} disabled={ceilingBusy} oninput={(e) => (ceiling = e.currentTarget.value)} />
							<Button size="sm" variant="secondary" disabled={!ceilingDirty || ceilingBusy} aria-label="Save plugin limit" onclick={saveCeiling}>{ceilingBusy ? 'Saving…' : 'Save'}</Button>
						</div>
					</div>
					<div class="flex flex-wrap items-center gap-3 px-4 py-3">
						<div class="min-w-0 flex-1">
							<Label for="allow-local-urls" class="text-sm font-medium">Allow private and LAN addresses for personal destinations</Label>
							<div class="text-muted-foreground text-xs">When off, only shared destinations and admins' own destinations may send to private or local network addresses. Link-local and metadata addresses are always refused.</div>
						</div>
						<Switch id="allow-local-urls" checked={allowLocal ?? true} disabled={allowBusy} aria-label="Allow private and LAN addresses for personal destinations" onCheckedChange={saveAllowLocal} />
					</div>
				</Card.Root>
			</section>
		{/if}

		{#if pluginNotifications.length}
			<section class="space-y-2">
				<div class="flex items-baseline justify-between gap-3 px-1">
					<h2 class="text-muted-foreground text-xs font-medium tracking-wider uppercase">Plugins</h2>
					<span class="text-muted-foreground text-xs">{consentCount ? `${consentCount} on` : 'None on'}</span>
				</div>
				<p class="text-muted-foreground px-1 text-xs">{admin ? 'Plugins ask Spooler to notify people; consent is off by default. Enabling a plugin seeds its templates as events (on), which you can switch off below or people can change for their own devices.' : 'Events from installed plugins.'}</p>
				<div class="space-y-3">
					{#each pluginNotifications as p (p.id)}
						<Card.Root class="gap-0 py-0">
							<div class="flex flex-wrap items-center gap-3 px-4 py-3">
								<div class="min-w-0 flex-1">
									<div class="text-sm font-medium break-words">{p.name} <span class="text-muted-foreground text-xs font-normal">{p.version}</span></div>
									<div class="text-muted-foreground text-xs">At most {p.burst} at once, {p.per_hour} per hour · pictures may be attached</div>
									{#if p.over_ceiling}<div class="text-warning text-xs">Above the admin limit of {p.ceiling}/h — notifications are muted until the ceiling is raised.</div>{/if}
								</div>
								{#if admin}
									{#key consentRev[p.id] ?? 0}<Switch checked={p.consent} disabled={eventsBusy} aria-label="{p.name} notifications on" onCheckedChange={(v) => setConsent(p, v)} />{/key}
								{:else if !p.consent}
									<Badge variant="secondary">Not enabled by an admin</Badge>
								{/if}
							</div>
							{#if p.templates.length}
								<div class="divide-y border-t">
									{#each p.templates as t (t.event)}
										<div class="flex items-center gap-4 px-4 py-2.5">
											<div class="min-w-0 flex-1">
												<div class="text-sm">{t.label}</div>
												{#if t.description}<div class="text-muted-foreground text-xs">{t.description}</div>{/if}
											</div>
											<Switch checked={t.enabled} disabled={eventsBusy} aria-label={t.label} onCheckedChange={(v) => setTemplate(t.event, v)} />
										</div>
									{/each}
								</div>
							{/if}
						</Card.Root>
					{/each}
				</div>
			</section>
		{/if}

	</div>
{/if}

<DestinationAddDialog bind:open={addOpen} {transports} oncreated={loadDestinations} />
