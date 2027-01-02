<script lang="ts">
	// Shared destinations: named admin targets for group chats, integrations and
	// system notifications, plus the events those shared destinations receive.
	import { onMount } from 'svelte';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { beforeNavigate, replaceState } from '$app/navigation';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import * as Tabs from '#lib/components/ui/tabs/index.js';
	import { ChevronRight, Plus, Camera, LoaderCircle } from '@lucide/svelte';
	import { toast } from 'svelte-sonner';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import DestinationCard from '#lib/spooler/DestinationCard.svelte';
	import DestinationAddDialog from '#lib/spooler/DestinationAddDialog.svelte';
	import { EVENT_GROUPS, EVENT_PRESETS, applyPreset, presetDescription, presetOf, type EventPreset } from '#lib/spooler/notify-events.js';
	import { normalizePluginNotifications, type PluginNotify } from '#lib/spooler/plugin-notify.js';
	import type { NotificationDestination, NotificationTransport } from '#lib/spooler/api-types.js';

	type Setting = { enabled: boolean; image?: boolean; [k: string]: number | boolean | undefined };
	const GROUPS = EVENT_GROUPS;
	type SharedTab = 'destinations' | 'events';
	const asTab = (value: string | null): SharedTab => (value === 'events' ? 'events' : 'destinations');

	let loading = $state(true);
	let failed = $state(false);
	let destinations = $state<NotificationDestination[]>([]);
	let transports = $state<NotificationTransport[]>([]);
	let addOpen = $state(false);
	let s = $state<Record<string, Setting>>({});
	let pluginNotifications = $state<PluginNotify[]>([]);
	let eventsBusy = $state(false);
	let baseline = $state<Record<string, Setting>>({});
	let dirty = $state(false);
	let openGroups = $state<Record<string, boolean>>({ [GROUPS[0].key]: true });
	const tab = $derived(asTab(page.url.searchParams.get('tab')));

	const hasDestinations = $derived(destinations.length > 0);
	const coreEvents = GROUPS.flatMap((g) => g.events);
	const eventKeys = coreEvents.map((e) => e.key);
	const pluginTemplates = $derived(pluginNotifications.flatMap((p) => p.templates));
	const pluginTotal = $derived(pluginTemplates.length);
	const pluginOn = $derived(pluginTemplates.filter((t) => t.enabled).length);
	const eventOn = $derived(coreEvents.filter((e) => s[e.key]?.enabled).length + pluginOn);
	const pluginSummary = $derived(pluginTotal ? `${pluginOn} of ${pluginTotal} on` : '');
	const preset = $derived(presetOf(s, eventKeys, pluginTemplates));

	function fill(raw: Record<string, Partial<Setting>>) {
		const out: Record<string, Setting> = {};
		for (const g of GROUPS) {
			for (const e of g.events) {
				const v = raw[e.key] ?? {};
				out[e.key] = { enabled: !!v.enabled };
				if (e.image) out[e.key].image = !!v.image;
				if (e.param) out[e.key][e.param.name] = (v[e.param.name] as number | undefined) ?? e.param.def;
			}
		}
		s = out;
	}

	async function loadDestinations() {
		const r = await fetch('/api/destinations').catch(() => null);
		const d = await r?.json().catch(() => null);
		if (r?.ok && d) destinations = d.destinations ?? [];
	}

	async function load() {
		loading = true;
		failed = false;
		const [dr, tr, er] = await Promise.all([
			fetch('/api/destinations').catch(() => null),
			fetch('/api/transports').catch(() => null),
			fetch('/api/shared-notifications').catch(() => null)
		]);
		if (!dr?.ok || !tr?.ok || !er?.ok) {
			failed = true;
			loading = false;
			return;
		}
		const dd = await dr.json();
		const td = await tr.json();
		const ed = await er.json();
		destinations = dd.destinations ?? [];
		transports = td.transports ?? [];
		fill(ed.events ?? {});
		baseline = cloneSettings(s);
		dirty = false;
		pluginNotifications = normalizePluginNotifications(ed.plugin_notifications);
		loading = false;
	}
	onMount(load);

	const onCount = (g: (typeof GROUPS)[number]) => `${g.events.filter((e) => s[e.key]?.enabled).length} of ${g.events.length} on`;
	const groupActive = (g: (typeof GROUPS)[number]) => g.events.some((e) => s[e.key]?.enabled);
	function cloneSettings(v: Record<string, Setting>): Record<string, Setting> {
		return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, { ...x }]));
	}
	function clonePlugins(v: PluginNotify[]): PluginNotify[] {
		return v.map((p) => ({ ...p, templates: p.templates.map((t) => ({ ...t })) }));
	}
	function eventsBody(settings: Record<string, Setting>, plugins: PluginNotify[]) {
		return Object.fromEntries([
			...Object.entries(settings).map(([k, v]) => {
				const setting: Record<string, unknown> = { enabled: !!v.enabled };
				if (typeof v.image === 'boolean') setting.image = v.image;
				for (const p of ['threshold', 'minutes', 'layer']) if (typeof v[p] === 'number') setting[p] = v[p];
				return [k, setting];
			}),
			...plugins.flatMap((p) => p.templates.map((t) => [t.event, { enabled: !!t.enabled }]))
		]);
	}
	async function persistEvents(settings: Record<string, Setting>, plugins: PluginNotify[]): Promise<string | null> {
		const r = await fetch('/api/shared-notifications', {
			method: 'POST', headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify({ events: eventsBody(settings, plugins) })
		}).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		return r?.ok ? null : d?.error || 'Could not save shared events';
	}
	function withSavedParams(settings: Record<string, Setting>): Record<string, Setting> {
		const out = cloneSettings(settings);
		for (const [key, base] of Object.entries(baseline)) {
			if (!out[key]) continue;
			if (typeof base.image === 'boolean') out[key].image = base.image;
			for (const p of ['threshold', 'minutes', 'layer']) {
				if (typeof base[p] === 'number') out[key][p] = base[p];
			}
		}
		return out;
	}
	async function saveChange(nextS: Record<string, Setting>, nextPlugins: PluginNotify[],
		prevS: Record<string, Setting>, prevPlugins: PluginNotify[]) {
		if (eventsBusy) return;
		const payloadS = withSavedParams(nextS);
		s = nextS;
		pluginNotifications = nextPlugins;
		eventsBusy = true;
		try {
			const error = await persistEvents(payloadS, nextPlugins);
			if (error) {
				s = prevS;
				pluginNotifications = prevPlugins;
				toast.error(error);
			} else {
				baseline = cloneSettings(payloadS);
				dirty = dirty && Object.entries(s).some(([k, v]) => {
					const b = payloadS[k];
					return !!b && (v.image !== b.image || ['threshold', 'minutes', 'layer'].some((p) => v[p] !== b[p]));
				});
			}
		} finally {
			eventsBusy = false;
		}
	}
	async function saveDraft() {
		if (eventsBusy || !dirty) return;
		eventsBusy = true;
		try {
			const error = await persistEvents(s, pluginNotifications);
			if (error) return void toast.error(error);
			baseline = cloneSettings(s);
			dirty = false;
			toast('Shared events saved');
		} finally {
			eventsBusy = false;
		}
	}
	function discardDraft() {
		if (eventsBusy) return;
		s = cloneSettings(baseline);
		dirty = false;
	}
	beforeNavigate(({ cancel }) => {
		if (dirty && !confirm('Discard unsaved shared event changes?')) cancel();
	});
	onMount(() => {
		const warn = (e: BeforeUnloadEvent) => {
			if (dirty) e.preventDefault();
		};
		window.addEventListener('beforeunload', warn);
		return () => window.removeEventListener('beforeunload', warn);
	});
	function usePreset(p: EventPreset) {
		if (eventsBusy) return;
		const prevS = cloneSettings(s);
		const prevPlugins = clonePlugins(pluginNotifications);
		const nextS = cloneSettings(s);
		const nextPlugins = clonePlugins(pluginNotifications);
		applyPreset(nextS, eventKeys, p, nextPlugins.flatMap((x) => x.templates));
		void saveChange(nextS, nextPlugins, prevS, prevPlugins);
	}
	function setEvent(e: { key: string }, enabled: boolean) {
		if (eventsBusy) return;
		const prevS = cloneSettings(s);
		const prevPlugins = clonePlugins(pluginNotifications);
		const nextS = cloneSettings(s);
		nextS[e.key] = { ...(nextS[e.key] ?? { enabled: false }), enabled };
		void saveChange(nextS, prevPlugins, prevS, prevPlugins);
	}
	function setImage(e: { key: string }, image: boolean) {
		if (eventsBusy) return;
		const nextS = cloneSettings(s);
		nextS[e.key] = { ...(nextS[e.key] ?? { enabled: false }), image };
		s = nextS;
		dirty = true;
	}
	function setParam(e: { key: string }, name: string, value: number) {
		if (eventsBusy) return;
		const nextS = cloneSettings(s);
		nextS[e.key] = { ...(nextS[e.key] ?? { enabled: false }), [name]: value };
		s = nextS;
		dirty = true;
	}
	function setTemplate(eventKey: string, enabled: boolean) {
		if (eventsBusy) return;
		const prevS = cloneSettings(s);
		const prevPlugins = clonePlugins(pluginNotifications);
		const nextPlugins = clonePlugins(pluginNotifications).map((p) => ({
			...p, templates: p.templates.map((t) => (t.event === eventKey ? { ...t, enabled } : t))
		}));
		void saveChange(prevS, nextPlugins, prevS, prevPlugins);
	}
	function chooseEvents() {
		openGroups = { ...Object.fromEntries(GROUPS.map((g) => [g.key, true])), ...(pluginTotal ? { plugins: true } : {}) };
	}
	function toggleGroup(key: string) {
		openGroups = { ...openGroups, [key]: !(openGroups[key] ?? false) };
	}
	function selectTab(value: string) {
		const next = asTab(value);
		const url = new URL(page.url.href);
		if (next === 'events') url.searchParams.set('tab', 'events');
		else url.searchParams.delete('tab');
		if (url.href !== page.url.href) {
			void replaceState(url, page.state).catch((e) => toast.error((e as Error).message || 'Could not update the address'));
		}
	}



</script>

<SettingsHeader title="Shared destinations" description="Named targets for group chats, integrations and system notifications." />

{#if loading}
	<p class="text-muted-foreground flex items-center gap-2 text-sm"><LoaderCircle class="size-4 animate-spin" />Loading…</p>
{:else if failed}
	<Card.Root><Card.Content><p class="text-danger text-sm" role="alert">Could not load shared destinations.</p></Card.Content></Card.Root>
{:else}
	<Tabs.Root value={tab} onValueChange={selectTab} class="max-w-2xl">
		<Tabs.List aria-label="Shared destinations views" class="w-full sm:w-fit">
			<Tabs.Trigger value="destinations">Destinations ({destinations.length})</Tabs.Trigger>
			<Tabs.Trigger value="events">Shared events ({eventOn} on)</Tabs.Trigger>
		</Tabs.List>

		<Tabs.Content value="destinations" class="space-y-4 pt-3">
			<div class="flex flex-wrap items-center justify-between gap-3 px-1">
				<p class="text-muted-foreground text-xs">Each destination picks a transport from Plugins and keeps its own configuration. The same transport can have several destinations.</p>
				<Button aria-label="Add destination" onclick={() => (addOpen = true)}><Plus /><span class="hidden sm:inline">Add destination</span></Button>
			</div>
			{#if destinations.length}
				<div class="space-y-3">
					{#each destinations as d (d.id)}
						<DestinationCard destination={d} admin onchanged={loadDestinations} />
					{/each}
				</div>
			{:else}
				<Card.Root class="border-dashed">
					<Card.Content class="flex flex-col items-start gap-3 py-4">
						<div>
							<div class="text-sm font-medium">Add your first shared destination</div>
							<p class="text-muted-foreground mt-0.5 text-xs">A group chat, automation or webhook. You’ll choose shared events after that.</p>
						</div>
						<Button size="sm" onclick={() => (addOpen = true)}><Plus />Add your first destination</Button>
					</Card.Content>
				</Card.Root>
			{/if}
		</Tabs.Content>

		<Tabs.Content value="events" class="space-y-4 pt-3">
			<p class="text-muted-foreground px-1 text-xs">
				These events go to every shared destination. Transports are enabled under <a class="underline" href={resolve('/settings/plugins')}>Plugins</a>; personal events are under <a class="underline" href={resolve('/settings/notifications')}>Notifications</a>.
			</p>
			{#if hasDestinations}
				<div class="flex flex-wrap items-center gap-x-2 gap-y-2">
					<span class="text-xs font-medium">Start from</span>
					{#each EVENT_PRESETS as p (p.key)}
						<Button type="button" size="sm" variant={preset === p.key ? 'default' : 'secondary'} aria-pressed={preset === p.key} disabled={eventsBusy} onclick={() => usePreset(p.key)}>{p.label}</Button>
					{/each}
					<Button type="button" size="sm" variant={preset === 'custom' ? 'default' : 'secondary'} aria-pressed={preset === 'custom'} onclick={chooseEvents}>Choose events</Button>
				</div>
				<p class="text-muted-foreground px-1 text-xs">{presetDescription(preset, coreEvents, pluginTotal > 0)}</p>
				{#each GROUPS as g (g.key)}
					{@const open = openGroups[g.key] ?? false}
					<div class="space-y-1.5">
						<div class="flex items-baseline justify-between gap-3 px-1">
							<h3 class="text-sm font-semibold">
								<button type="button" class="flex items-center gap-1.5 text-left" aria-expanded={open} onclick={() => toggleGroup(g.key)}>
									<ChevronRight class="text-muted-foreground size-4 transition-transform {open ? 'rotate-90' : ''}" aria-hidden="true" />{g.title}
								</button>
							</h3>
							<span class={groupActive(g) ? 'text-foreground text-xs font-medium' : 'text-muted-foreground text-xs'}>{onCount(g)}</span>
						</div>
						{#if open}
							<Card.Root class="gap-0 divide-y py-0">
								{#each g.events as e (e.key)}
									{#if s[e.key]}
										<div class="flex flex-col gap-3 px-4 py-3 sm:flex-row sm:flex-wrap sm:items-center sm:gap-x-3 sm:gap-y-2">
											<div class="min-w-0 flex-1">
												<div class="text-sm font-medium">{e.label}</div>
												<div class="text-muted-foreground text-xs">{e.desc}</div>
											</div>
											<div class="flex flex-wrap items-center gap-x-3 gap-y-2">
												{#if e.param}
													<label class="text-muted-foreground flex items-center gap-2 text-xs">{e.param.label}
														<Input type="number" class="h-8 w-24" min={e.param.min} max={e.param.max} value={s[e.key][e.param.name] as number} disabled={eventsBusy}
															onchange={(ev) => setParam(e, e.param!.name, parseFloat(ev.currentTarget.value) || e.param!.def)} /></label>
												{/if}
												{#if e.image}
													<label class="text-muted-foreground flex items-center gap-2 text-xs"><Checkbox checked={!!s[e.key].image} disabled={eventsBusy} onCheckedChange={(v) => setImage(e, !!v)} /><Camera class="size-3.5" />Include photo</label>
												{/if}
												<Switch checked={s[e.key].enabled} disabled={eventsBusy} aria-label={e.label} onCheckedChange={(v) => setEvent(e, v)} />
											</div>
										</div>
									{/if}
								{/each}
							</Card.Root>
						{/if}
					</div>
				{/each}
				{#if pluginTotal}
					{@const pluginOpen = openGroups.plugins ?? false}
					<div class="space-y-1.5">
						<div class="flex items-baseline justify-between gap-3 px-1">
							<h3 class="text-sm font-semibold">
								<button type="button" class="flex items-center gap-1.5 text-left" aria-expanded={pluginOpen} onclick={() => toggleGroup('plugins')}>
									<ChevronRight class="text-muted-foreground size-4 transition-transform {pluginOpen ? 'rotate-90' : ''}" aria-hidden="true" />Plugin events
								</button>
							</h3>
							<span class={pluginOn ? 'text-foreground text-xs font-medium' : 'text-muted-foreground text-xs'}>{pluginSummary}</span>
						</div>
						{#if pluginOpen}
							<Card.Root class="gap-0 divide-y py-0">
								{#each pluginNotifications as p (p.id)}
									{#each p.templates as t (t.event)}
										<div class="flex flex-col gap-3 px-4 py-3 sm:flex-row sm:items-center sm:gap-x-3">
											<div class="min-w-0 flex-1">
												<div class="text-sm font-medium">{p.name} · {t.label}</div>
												{#if t.description}<div class="text-muted-foreground text-xs">{t.description}</div>{/if}
											</div>
											<Switch checked={t.enabled} disabled={eventsBusy} aria-label="{p.name} {t.label}" onCheckedChange={(v) => setTemplate(t.event, v)} />
										</div>
									{/each}
								{/each}
							</Card.Root>
						{/if}
					</div>
				{/if}
			{:else}
				<Card.Root class="border-dashed">
					<Card.Content class="space-y-2 py-4">
						<div class="text-sm font-medium">Add a shared destination first</div>
						<p class="text-muted-foreground text-xs">Add one under Destinations, then choose the events here.</p>
					</Card.Content>
				</Card.Root>
			{/if}
		</Tabs.Content>
	</Tabs.Root>
	{#if dirty}
		<div class="bg-background/95 fixed inset-x-3 bottom-[calc(3.5rem+env(safe-area-inset-bottom))] z-40 flex items-center justify-between gap-3 rounded-xl border px-4 py-2 shadow-lg md:inset-x-auto md:bottom-4 md:left-1/2 md:w-full md:max-w-xl md:-translate-x-1/2" role="region" aria-label="Unsaved changes">
			<span class="text-xs font-medium">Unsaved changes</span>
			<div class="flex items-center gap-2">
				<Button size="sm" variant="secondary" onclick={discardDraft}>Discard</Button>
				<Button size="sm" disabled={eventsBusy} onclick={saveDraft}>{eventsBusy ? 'Saving…' : 'Save'}</Button>
			</div>
		</div>
	{/if}
{/if}

<DestinationAddDialog bind:open={addOpen} {transports} admin oncreated={loadDestinations} />
