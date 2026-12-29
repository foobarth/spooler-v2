<script lang="ts">
	// Notifications: shared channels (built-in browser push + MQTT, plus the
	// generic fields declared by enabled channel plugins), per-user channels and
	// event choices. An admin (settings.manage) edits the shared setup; everyone
	// with notify.channels can configure their own channels.
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import * as Select from '#lib/components/ui/select/index.js';
	import { toast } from 'svelte-sonner';
	import { Camera, LoaderCircle } from '@lucide/svelte';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import FeaturePanel from '#lib/spooler/FeaturePanel.svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import { subscribePush, unsubscribePush, currentDeviceId } from '#lib/spooler/push.js';
	import { ask } from '#lib/spooler/confirm.svelte.js';
	import { consentedPluginCount, normalizePluginNotifications, notificationSettingsBody, userNotificationEvents, type PluginNotify } from '#lib/spooler/plugin-notify.js';
	import {
		canConfigureOwnChannels, canManageSharedChannels, channelDisplayState, channelFieldVisible,
		channelPatch, channelStatusLabel, configuredChannelCount, disabledPluginChannels,
		enabledPluginChannels, initialChannelDraft, isSecretField, patchEmpty, visibleChannelFields,
		type ChannelDraft, type NotificationChannel, type NotificationChannelField
	} from '#lib/spooler/notification-channels.js';
	import type {
		FeatureInfo as Feat, IntegrationField as Field, MeProfile, UserChannelView as MyChan,
		NotificationChannelInfo as ApiChannelInfo
	} from '#lib/spooler/api-types.js';

	type Param = { name: string; label: string; def: number; min: number; max: number };
	type Ev = { key: string; label: string; desc: string; image?: boolean; param?: Param; perm?: string };
	type Setting = { enabled: boolean; image?: boolean; [k: string]: number | boolean | undefined };
	type MyChanView = MyChan & { label?: string; help?: string; user_help?: string };
	type FieldDraft = Record<string, string | boolean>;

	const t = (name: string, label: string, def: number, max: number): Param => ({ name, label, def, min: 1, max });
	const GROUPS: { key: string; title: string; events: Ev[] }[] = [
		{ key: 'progress', title: 'Print progress', events: [
			{ key: 'finished', label: 'Print complete', desc: 'When a print finishes or is cancelled', image: true },
			{ key: 'layer', label: 'Layer checkpoint', desc: 'When a specific layer number is reached', image: true, param: { name: 'layer', label: 'Notify at layer', def: 1, min: 1, max: 100000 } },
			{ key: 'started', label: 'Print started', desc: 'When a print begins', image: true },
			{ key: 'paused', label: 'Print paused', desc: "When a print pauses, with the cause (pauses you start from Spooler aren't announced)", image: true }
		] },
		{ key: 'problems', title: 'Problems', events: [
			{ key: 'nozzle_printing', label: 'Nozzle overheat', desc: 'When the nozzle exceeds a temperature during printing', param: t('threshold', 'Temperature (°C)', 260, 400) },
			{ key: 'error', label: 'Print error', desc: 'When the printer reports an error, with the cause and code when known -- during a print, or a standalone run (e.g. a failed bed levelling/calibration)', image: true },
			{ key: 'filament_runout', label: 'Filament runout', desc: 'When the printer stops because filament ran out', image: true },
			{ key: 'spaghetti', label: 'Possible print failure', desc: 'When the spaghetti detector thinks a print is failing (set up under Settings → Camera & monitoring)', image: true },
			{ key: 'offline', label: 'Printer offline', desc: 'When a printer has been unreachable for a while, and when it comes back', param: { name: 'minutes', label: 'Minutes offline before notifying', def: 5, min: 1, max: 1440 } }
		] },
		{ key: 'status', title: 'Reminders and status', events: [
			{ key: 'nozzle_idle', label: 'Nozzle still hot', desc: 'When the nozzle is above a set temperature while idle', param: t('threshold', 'Temperature (°C)', 50, 400) },
			{ key: 'nozzle_cooled', label: 'Nozzle cooled down', desc: 'When the nozzle was hot while idle and has cooled below a set temperature — for power-off automations', param: t('threshold', 'Temperature (°C)', 50, 400) },
			{ key: 'bed_cooled', label: 'Bed cooled down', desc: 'When the print bed has cooled below a set temperature — for power-off automations and safe part removal', param: t('threshold', 'Temperature (°C)', 40, 120) },
			{ key: 'spool_low', label: 'Spool almost empty', desc: 'When a spool drops below a set amount of filament', param: t('threshold', 'Remaining (g)', 100, 5000) },
			{ key: 'firmware', label: 'Firmware changed', desc: 'When a printer reports a different firmware version than before (and whether it is tested with Spooler)' },
			{ key: 'service', label: 'Service due', desc: 'When a service reminder in the logbook has come due (set under Service)' },
			{ key: 'auto_power_off', label: 'Switched off after cooldown', desc: "When Spooler switches a printer's plug off after a print, once the nozzle has cooled (switch it on per power button)" },
			{ key: 'requests', label: 'New print request', desc: 'When someone asks for a print (only sent to those who handle requests)', perm: 'requests.manage' }
		] }
	];

	const CORE_CHANNELS = [
		{ key: 'mqtt', feature: 'notify_mqtt', title: 'MQTT', help: 'Publishes each notification as JSON to a topic on your MQTT broker (spooler/notification), with the picture on spooler/notification/image. Uses the broker set under Settings → MQTT; automations on your broker (Home Assistant among them) can act on it.' },
		{ key: 'webpush', feature: 'notify_webpush', title: 'Browser push', help: 'Notifications on this device, even when the app is closed. Allow notifications in your browser when asked.' }
	];

	const admin = $derived(canManageSharedChannels(live.perms));
	const ownChannels = $derived(canConfigureOwnChannels(live.perms));
	const allowed = (e: Ev) => !e.perm || live.perms.includes(e.perm);

	let loading = $state(true);
	let saving = $state(false);
	let s = $state<Record<string, Setting>>({});
	let pluginNotifications = $state<PluginNotify[]>([]);
	const consentCount = $derived(consentedPluginCount(pluginNotifications));
	let ceiling = $state<string | number>('');
	let fields = $state<Field[]>([]);
	let tests = $state<Record<string, { ok: boolean; message: string } | null>>({});
	let mqttDraft = $state<Record<string, string | number | boolean>>({});
	let channels = $state<NotificationChannel[]>([]);
	let channelDrafts = $state<Record<string, FieldDraft>>({});
	let myChans = $state<Record<string, MyChanView>>({});
	let myDrafts = $state<Record<string, FieldDraft>>({});
	let devices = $state<MeProfile['devices']>([]);
	let thisDevice = $state<string | null>(null);
	const feat = $derived(live.features as unknown as Record<string, Feat>);
	const pluginCards = $derived(enabledPluginChannels(channels));
	const disabledPlugins = $derived(disabledPluginChannels(channels));
	const sharedOn = $derived(configuredChannelCount(channels));
	const mqttFields = $derived(fields.filter((f) => f.key.startsWith('mqtt.')));
	const coreMqtt = $derived(channels.find((c) => c.core && c.key === 'mqtt'));

	function fill(raw: Record<string, Partial<Setting>>) {
		const out: Record<string, Setting> = {};
		for (const g of GROUPS)
			for (const e of g.events) {
				const v = raw[e.key] ?? {};
				out[e.key] = { enabled: !!v.enabled };
				if (e.image) out[e.key].image = !!v.image;
				if (e.param) out[e.key][e.param.name] = (v[e.param.name] as number | undefined) ?? e.param.def;
			}
		s = out;
	}

	function setChannels(raw: unknown, keep = false) {
		const list = Array.isArray(raw) ? (raw as ApiChannelInfo[]).map((c) => c as unknown as NotificationChannel) : [];
		channels = list;
		if (!keep) {
			channelDrafts = Object.fromEntries(list.filter((c) => c.plugin_id).map((c) => [c.key, initialChannelDraft(c.fields ?? [])]));
		} else {
			for (const c of list.filter((x) => x.plugin_id)) {
				channelDrafts[c.key] = { ...initialChannelDraft(c.fields ?? []), ...(channelDrafts[c.key] ?? {}) };
			}
		}
	}

	// keep: typed values in other cards survive a reload (after a test).
	async function loadShared(keep = false) {
		const r = await fetch('/api/integrations').catch(() => null);
		if (r?.ok) {
			const d = await r.json();
			fields = d.fields;
			tests = { ...tests, ...(d.tests ?? {}) };
			const ceilingField = (d.fields as Field[]).find((f) => f.key === 'notify.plugin_per_hour');
			if (ceilingField && (!keep || ceiling === '')) ceiling = String(ceilingField.value ?? '');
			const typed = keep ? { ...mqttDraft } : {};
			mqttDraft = {
				...Object.fromEntries((d.fields as Field[]).filter((f) => f.key.startsWith('mqtt.')).map((f) => [f.key, f.type === 'secret' ? '' : (f.value ?? (f.type === 'bool' ? false : ''))])),
				...typed
			};
		}
		const nr = await fetch('/api/notification-settings').catch(() => null);
		if (nr?.ok) {
			const nd = await nr.json();
			setChannels(nd.channels ?? [], keep);
		}
	}

	async function loadMine() {
		const r = await fetch('/api/my-channels').catch(() => null);
		if (!r?.ok) return;
		const d = await r.json();
		setMine(d.channels ?? {});
	}

	function setMine(ch: Record<string, MyChanView>, keep = false) {
		myChans = ch;
		if (keep) {
			for (const [k, c] of Object.entries(ch))
				myDrafts[k] = { ...initialChannelDraft((c.fields ?? []) as unknown as NotificationChannelField[]), ...(myDrafts[k] ?? {}) };
		} else {
			myDrafts = Object.fromEntries(Object.entries(ch).map(([k, c]) => [
				k, initialChannelDraft((c.fields ?? []) as unknown as NotificationChannelField[])
			]));
		}
	}

	function setPluginNotifications(raw: unknown) {
		pluginNotifications = normalizePluginNotifications(raw);
	}

	async function refreshNotificationData() {
		const r = await fetch(admin ? '/api/notification-settings' : '/api/my-notifications').catch(() => null);
		const d = r?.ok ? await r.json().catch(() => ({})) : {};
		setPluginNotifications(d.plugin_notifications);
	}

	async function loadDevices() {
		const r = await fetch('/api/me').catch(() => null);
		if (r?.ok) devices = (await r.json().catch(() => ({})))?.devices ?? [];
	}
	const addedDate = (ts?: number | string) => {
		if (!ts) return '';
		const d = typeof ts === 'number' ? new Date(ts * 1000) : new Date(ts);
		return isNaN(+d) ? '' : d.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
	};
	async function removeDevice(dev: MeProfile['devices'][number]) {
		if (!(await ask({ title: `Stop push notifications to ${dev.name}?`, action: 'Remove', destructive: true }))) return;
		const r = await fetch('/api/me/devices/' + encodeURIComponent(dev.id), { method: 'DELETE' }).catch(() => null);
		if (!r?.ok) return toast.error('Could not remove the device');
		toast('Device removed');
		loadDevices();
	}

	async function setConsent(p: PluginNotify, enabled: boolean) {
		const r = await fetch(`/api/plugins/${encodeURIComponent(p.id)}/notify`, {
			method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enabled })
		}).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		if (!r?.ok) return toast.error(d?.error || 'Could not update plugin notifications');
		await refreshNotificationData();
		toast(enabled ? `${p.name} notifications enabled` : `${p.name} notifications disabled`);
	}

	onMount(async () => {
		for (let i = 0; i < 50 && !live.perms.length; i++) await new Promise((r) => setTimeout(r, 100));
		if (admin) await loadShared();
		if (ownChannels) await loadMine();
		await Promise.all([loadDevices(), currentDeviceId().then((id) => (thisDevice = id))]);
		const r = await fetch(admin ? '/api/notification-settings' : '/api/my-notifications').catch(() => null);
		const d = r?.ok ? await r.json().catch(() => ({})) : {};
		setPluginNotifications(d.plugin_notifications);
		if (admin) setChannels(d.channels ?? []);
		fill(admin ? d : Object.fromEntries(Object.entries(d.events ?? {}).map(([k, on]) => [k, { enabled: !!on }])));
		loading = false;
	});

	const onCount = (g: (typeof GROUPS)[number]) => {
		const evs = g.events.filter(allowed);
		const on = evs.filter((e) => s[e.key]?.enabled).length;
		return on ? `${on} of ${evs.length} on` : 'None on';
	};
	const allEvents = $derived(GROUPS.flatMap((g) => g.events.filter(allowed)));
	const totalEvents = $derived(allEvents.length);
	const totalOn = $derived(allEvents.filter((e) => s[e.key]?.enabled).length);
	const myOn = $derived(devices.length + Object.values(myChans).filter((c) => c.enabled && c.configured).length);

	async function setChannel(feature: string, enabled: boolean) {
		const r = await fetch('/api/features', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ key: feature, enabled }) }).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		if (!r?.ok) return toast.error(d?.error || 'Could not update');
		live.applyFeatures(d.features);
		if (admin) await loadShared(true);
	}

	async function saveMqttFields() {
		const values: Record<string, string | number | boolean> = {};
		for (const f of mqttFields.filter((x) => !x.locked)) values[f.key] = mqttDraft[f.key];
		if (!Object.keys(values).length) return true;
		const r = await fetch('/api/integrations', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ values }) }).catch(() => null);
		if (!r?.ok) {
			toast.error((await r?.json().catch(() => ({})))?.error || 'Could not save');
			return false;
		}
		return true;
	}

	async function saveSharedChannel(key: string) {
		const ch = channels.find((c) => c.key === key);
		if (!ch) return true;
		const patch = channelPatch(ch.fields ?? [], channelDrafts[key] ?? {}, []);
		if (patchEmpty(patch)) return true;
		const r = await fetch(`/api/notification-settings/channels/${encodeURIComponent(key)}`, {
			method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(patch)
		}).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		if (!r?.ok) {
			toast.error(d?.error || 'Could not save');
			return false;
		}
		const updated = d.channel as unknown as NotificationChannel | null;
		if (updated) {
			channels = channels.map((c) => (c.key === key ? updated : c));
			channelDrafts[key] = initialChannelDraft(updated.fields ?? []);
		}
		return true;
	}

	async function clearSharedSecret(key: string, field: string) {
		const r = await fetch(`/api/notification-settings/channels/${encodeURIComponent(key)}`, {
			method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ clear: [field] })
		}).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		if (!r?.ok) return toast.error(d?.error || 'Could not remove');
		const updated = d.channel as unknown as NotificationChannel | null;
		if (updated) {
			channels = channels.map((c) => (c.key === key ? updated : c));
			channelDrafts[key] = initialChannelDraft(updated.fields ?? []);
		}
		toast('Removed');
	}

	let testing = $state<string | null>(null);
	async function testChannel(key: string) {
		testing = key;
		try {
			if (key === 'webpush') {
				if ((await Notification.requestPermission()) !== 'granted') return toast.error('Allow notifications in browser settings first');
				if (!(await subscribePush())) return toast.error('Could not register push subscription');
				const r = await fetch('/api/push-test', { method: 'POST' }).catch(() => null);
				if (r?.ok) toast('Test notification sent — check your phone');
				else toast.error((await r?.json().catch(() => ({})))?.error || 'Failed to send test notification');
				return;
			}
			if (key === 'mqtt') {
				if (!(await saveMqttFields())) return;
			} else if (!(await saveSharedChannel(key))) return;
			const r = await fetch(`/api/integrations/${encodeURIComponent(key)}/test`, { method: 'POST' }).catch(() => null);
			const d = await r?.json().catch(() => ({}));
			if (r?.status === 403) toast.error(d?.error === 'channel_disabled' ? 'Enable this channel plugin under Settings → Plugins first' : 'Switch this channel on first');
			else if (d?.ok) toast(d.message || 'Sent');
			else toast.error(d?.message || 'Failed');
			if (r?.status === 200) tests = { ...tests, [key]: { ok: !!d?.ok, message: String(d?.message ?? '') } };
			await loadShared(true);
		} finally {
			testing = null;
		}
	}

	// ── My channels ──
	async function patchMine(body: object) {
		const r = await fetch('/api/my-channels', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		if (!r?.ok) {
			toast.error(d?.error || 'Could not save');
			return null;
		}
		return d.channels as Record<string, MyChanView>;
	}
	async function saveMine(key: string) {
		const ch = myChans[key];
		if (!ch) return false;
		const patch = channelPatch((ch.fields ?? []) as unknown as NotificationChannelField[], myDrafts[key] ?? {}, []);
		const updated = await patchMine({ channel: key, enabled: ch.enabled, ...patch });
		if (!updated) return false;
		const fresh = updated[key];
		myChans = { ...myChans, [key]: fresh };
		myDrafts = { ...myDrafts, [key]: initialChannelDraft((fresh?.fields ?? []) as unknown as NotificationChannelField[]) };
		return true;
	}
	async function testMine(key: string) {
		testing = 'my-' + key;
		try {
			if (!(await saveMine(key))) return;
			const r = await fetch(`/api/my-channels/${encodeURIComponent(key)}/test`, { method: 'POST' }).catch(() => null);
			const d = await r?.json().catch(() => ({}));
			if (d?.ok) toast(d.message || 'Sent');
			else toast.error(d?.message || 'Failed');
		} finally {
			testing = null;
		}
	}
	async function clearMine(key: string, field: string) {
		const updated = await patchMine({ channel: key, clear: [field] });
		if (updated) {
			setMine(updated, true);
			if (myDrafts[key]) myDrafts[key][field] = '';
			toast('Removed');
		}
	}

	// ── Save ──
	async function save() {
		saving = true;
		try {
			const anyOn = Object.values(s).some((v) => v.enabled);
			if (live.enabled('notify_webpush') && 'Notification' in window) {
				if (anyOn) {
					if ((await Notification.requestPermission()) !== 'granted') toast('Browser notifications are blocked — other channels still work');
					else if (!(await subscribePush())) toast('Push subscription failed — browser notifications may not arrive when the app is closed');
				} else await unsubscribePush();
			}
			if (ownChannels) for (const k of Object.keys(myChans)) if (!(await saveMine(k))) return;
			if (admin && ceiling !== '') {
				const cr = await fetch('/api/integrations', {
					method: 'PATCH', headers: { 'Content-Type': 'application/json' },
					body: JSON.stringify({ values: { 'notify.plugin_per_hour': Number(ceiling) } })
				}).catch(() => null);
				const cd = await cr?.json().catch(() => ({}));
				if (!cr?.ok) return toast.error(cd?.error || 'Could not save the plugin notification limit');
			}
			let r: Response | null;
			if (admin) {
				if (!(await saveMqttFields())) return;
				for (const c of pluginCards) if (!(await saveSharedChannel(c.key))) return;
				r = await fetch('/api/notification-settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(notificationSettingsBody(s, pluginNotifications)) }).catch(() => null);
				if (r?.ok) await fetch('/api/my-notifications', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ events: null }) }).catch(() => {});
			} else {
				const coreEvents = Object.fromEntries(Object.entries(s).map(([k, v]) => [k, !!v.enabled]));
				const events = userNotificationEvents(coreEvents, pluginNotifications);
				r = await fetch('/api/my-notifications', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ events }) }).catch(() => null);
			}
			if (r?.ok) {
				toast('Notification settings saved');
				goto(resolve('/settings'));
			} else toast.error('Failed to save notification settings');
		} finally {
			saving = false;
		}
	}
</script>

{#snippet channelField(id: string, f: NotificationChannelField, values: FieldDraft, onClear: (key: string) => void, single = false)}
	{#if f.type === 'bool'}
		<div class="flex items-center justify-between gap-4 sm:col-span-2">
			<div class="min-w-0 flex-1">
				<Label for={id} class="font-normal">{f.label}</Label>
				{#if f.help}<p class="text-muted-foreground text-xs">{f.help}</p>{/if}
			</div>
			<Switch id={id} checked={!!values[f.key]} onCheckedChange={(v) => (values[f.key] = v)} />
		</div>
	{:else}
		<div class="space-y-1.5 {single ? 'sm:col-span-2' : ''}">
			<Label for={id} class="font-normal">{f.label}{f.required ? ' *' : ''}</Label>
			<div class="flex gap-2">
				{#if f.type === 'choice'}
					<Select.Root type="single" value={String(values[f.key] ?? '')} onValueChange={(v) => (values[f.key] = v)}>
						<Select.Trigger id={id} class="w-full min-w-0">{String(values[f.key] ?? '') || '—'}</Select.Trigger>
						<Select.Content>
							{#if !f.required}<Select.Item value="" label="—">—</Select.Item>{/if}
							{#each f.choices ?? [] as c (c)}<Select.Item value={c} label={c}>{c}</Select.Item>{/each}
						</Select.Content>
					</Select.Root>
				{:else}
					<Input {id} autocomplete="off" class="min-w-0 flex-1"
						type={isSecretField(f) ? 'password' : f.type === 'int' || f.type === 'float' ? 'number' : f.type === 'url' ? 'url' : 'text'}
						min={f.min ?? undefined} max={f.max ?? undefined} step={f.type === 'float' ? 'any' : undefined}
						placeholder={isSecretField(f) ? (f.set ? '•••• (leave blank to keep)' : 'Not set') : (f.placeholder || '')}
						value={values[f.key] as string} oninput={(e) => (values[f.key] = e.currentTarget.value)} />
				{/if}
				{#if isSecretField(f) && f.set}
					<Button size="sm" variant="secondary" onclick={() => onClear(f.key)}>Remove</Button>
				{/if}
			</div>
			{#if isSecretField(f) && f.error}<p class="text-danger text-xs">{f.error}</p>{/if}
			{#if f.fallback_shared && f.fallback_set}<p class="text-muted-foreground text-xs">Blank uses the shared setting.</p>{/if}
			{#if f.help}<p class="text-muted-foreground text-xs">{f.help}</p>{/if}
		</div>
	{/if}
{/snippet}

<SettingsHeader title="Notifications" description={admin ? 'Where notifications go, and which events send one.' : 'Which events reach your own devices and channels.'} />

{#if loading}
	<p class="text-muted-foreground flex items-center gap-2 text-sm"><LoaderCircle class="size-4 animate-spin" />Loading…</p>
{:else}
	<div class="max-w-2xl space-y-6">
		<FeaturePanel keys={['notifications']} />

		{#if admin}
			<section class="space-y-2">
				<div class="flex items-baseline justify-between gap-3 px-1">
					<h2 class="text-muted-foreground text-xs font-medium tracking-wider uppercase">Shared channels</h2>
					<span class="text-muted-foreground text-xs">{sharedOn ? `${sharedOn} on` : 'None on'}</span>
				</div>
				<p class="text-muted-foreground px-1 text-xs">Used for Spooler's own notifications. Each keeps its own connection settings.</p>
				<div class="space-y-3">
					{#each CORE_CHANNELS as c (c.key)}
						{@const f = feat[c.feature]}
						{@const meta = c.key === 'mqtt' ? coreMqtt : channels.find((x) => x.core && x.key === c.key)}
						{#if f}
							<Card.Root class="gap-0 py-0">
								<div class="flex items-center gap-3 px-4 py-3">
									<div class="min-w-0 flex-1">
										<div class="flex flex-wrap items-center gap-2">
											<span class="text-sm font-medium">{c.title}</span>
											{#if f.missing}<span class="text-warning text-xs">Not set up</span>
											{:else if f.enabled}<span class="text-xs {meta?.active ?? f.enabled ? 'text-success' : 'text-muted-foreground'}">{meta?.active ?? f.enabled ? 'On' : 'Off'}</span>
											{:else}<span class="text-muted-foreground text-xs">Off</span>{/if}
										</div>
										<p class="text-muted-foreground text-xs">{c.help}</p>
									</div>
									<Switch checked={f.enabled} disabled={f.locked} aria-label="{c.title} on" onCheckedChange={(v) => setChannel(c.feature, v)} />
								</div>
								{#if c.key === 'mqtt' && mqttFields.length}
									<div class="grid grid-cols-1 gap-x-4 gap-y-3 border-t px-4 py-4 sm:grid-cols-2">
										{#each mqttFields as fl (fl.key)}
											{#if fl.type === 'bool'}
												<div class="flex items-center justify-between gap-4 sm:col-span-2">
													<div class="min-w-0 flex-1">
														<Label for="f-{fl.key}" class="font-normal">{fl.label}</Label>
														{#if fl.locked}<div class="text-warning text-xs">Locked by server configuration</div>{/if}
													</div>
													<Switch id="f-{fl.key}" checked={!!mqttDraft[fl.key]} disabled={fl.locked} onCheckedChange={(v) => (mqttDraft[fl.key] = v)} />
												</div>
											{:else}
												<div class="space-y-1.5">
													<Label for="f-{fl.key}" class="font-normal">{fl.label}</Label>
													<Input id="f-{fl.key}" class="min-w-0"
														type={fl.type === 'secret' ? 'password' : fl.type === 'int' ? 'number' : 'text'} autocomplete="off" disabled={fl.locked}
														placeholder={fl.type === 'secret' ? (fl.set ? '•••• (leave blank to keep)' : 'Not set') : ''}
														value={mqttDraft[fl.key] as string} oninput={(e) => (mqttDraft[fl.key] = e.currentTarget.value)} />
													{#if fl.locked}<span class="text-warning text-xs">Locked by server configuration</span>{/if}
												</div>
											{/if}
										{/each}
									</div>
								{/if}
								<div class="flex flex-wrap items-center gap-3 border-t px-4 py-3">
									<Button size="sm" variant="secondary" disabled={testing === c.key} onclick={() => testChannel(c.key)}>{testing === c.key ? 'Sending…' : 'Send test'}</Button>
									{#if tests[c.key]}<span class="text-xs {tests[c.key]?.ok ? 'text-success' : 'text-danger'}">{tests[c.key]?.message}</span>{/if}
								</div>
							</Card.Root>
						{/if}
					{/each}

					{#each pluginCards as ch (ch.key)}
						{@const values = channelDrafts[ch.key] ?? {}}
						{@const visible = visibleChannelFields(ch.fields ?? [], values)}
						<Card.Root class="gap-0 py-0">
							<div class="flex items-center gap-3 px-4 py-3">
								<div class="min-w-0 flex-1">
									<div class="flex flex-wrap items-center gap-2">
										<span class="text-sm font-medium">{ch.label}</span>
										<span class="text-xs {channelDisplayState(ch) === 'unconfigured' ? 'text-warning' : 'text-muted-foreground'}">{channelStatusLabel(ch)}</span>
									</div>
									{#if ch.help}<p class="text-muted-foreground text-xs">{ch.help}</p>{/if}
								</div>
							</div>
							<div class="grid grid-cols-1 gap-x-4 gap-y-3 border-t px-4 py-4 sm:grid-cols-2">
								{#each visible as f (f.key)}
									{@render channelField(`pl-${ch.key}-${f.key}`, f, values, (key) => clearSharedSecret(ch.key, key), visible.length === 1)}
								{/each}
							</div>
							<div class="flex flex-wrap items-center gap-3 border-t px-4 py-3">
								<Button size="sm" variant="secondary" disabled={testing === ch.key} onclick={() => testChannel(ch.key)}>{testing === ch.key ? 'Sending…' : 'Send test'}</Button>
								{#if tests[ch.key]}<span class="text-xs {tests[ch.key]?.ok ? 'text-success' : 'text-danger'}">{tests[ch.key]?.message}</span>{/if}
							</div>
						</Card.Root>
					{/each}

					{#if !pluginCards.length && disabledPlugins.length}
						<p class="text-muted-foreground px-1 text-xs">No notification channel plugins are enabled. Enable ntfy, Telegram, Discord, Mattermost, Webhook or another transport under <a class="underline" href={resolve('/settings/plugins')}>Settings → Plugins</a>.</p>
					{/if}
				</div>
			</section>
		{/if}

		{#if ownChannels || live.enabled('notify_webpush') || devices.length}
			<section class="space-y-2">
			<div class="flex items-baseline justify-between gap-3 px-1">
				<h2 class="text-muted-foreground text-xs font-medium tracking-wider uppercase">{ownChannels ? 'My destinations' : 'Devices'}</h2>
				<span class="text-muted-foreground text-xs">{myOn ? `${myOn} on` : 'None on'}</span>
			</div>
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
			{/if}

			{#if ownChannels && Object.keys(myChans).length}
				<div class="space-y-3">
					{#each Object.entries(myChans) as [key, ch] (key)}
						{@const values = myDrafts[key] ?? {}}
						{@const visible = visibleChannelFields((ch.fields ?? []) as unknown as NotificationChannelField[], values)}
						<Card.Root class="gap-0 py-0">
							<div class="flex items-center gap-3 px-4 py-3">
								<div class="min-w-0 flex-1">
									<div class="flex flex-wrap items-center gap-2">
										<span class="text-sm font-medium">{ch.label || key}</span>
										<span class="text-xs {channelDisplayState(ch) === 'unconfigured' ? 'text-warning' : 'text-muted-foreground'}">{channelStatusLabel(ch)}</span>
									</div>
									{#if ch.user_help || ch.help}<p class="text-muted-foreground text-xs">{ch.user_help || ch.help}</p>{/if}
								</div>
								<Switch bind:checked={myChans[key].enabled} aria-label="My {ch.label || key} on" />
							</div>
							{#if visible.length}
								<div class="grid grid-cols-1 gap-x-4 gap-y-3 border-t px-4 py-4 sm:grid-cols-2">
									{#each visible as f (f.key)}
										{@render channelField(`my-${key}-${f.key}`, f, values, (field) => clearMine(key, field), visible.length === 1)}
									{/each}
								</div>
							{/if}
							<div class="flex flex-wrap items-center gap-3 border-t px-4 py-3">
								<Button size="sm" variant="secondary" disabled={testing === 'my-' + key} onclick={() => testMine(key)}>{testing === 'my-' + key ? 'Sending…' : 'Send test'}</Button>
							</div>
						</Card.Root>
					{/each}
				</div>
			{:else if ownChannels}
				<p class="text-muted-foreground px-1 text-xs">No channel plugins are enabled for your own channels yet. Ask an admin to enable one under Settings → Plugins.</p>
			{/if}
			</section>
		{/if}

		{#if pluginNotifications.length}
			<section class="space-y-2">
				<div class="flex items-baseline justify-between gap-3 px-1">
					<h2 class="text-muted-foreground text-xs font-medium tracking-wider uppercase">Plugins</h2>
					<span class="text-muted-foreground text-xs">{consentCount ? `${consentCount} on` : 'None on'}</span>
				</div>
				<p class="text-muted-foreground px-1 text-xs">{admin ? 'Plugins ask Spooler to notify people; consent is off by default. Enabling a plugin seeds its templates as events (on), which you can switch off below or people can change for their own devices.' : 'Events from installed plugins.'}</p>
				{#if admin}
					<Card.Root class="gap-0 py-0">
						<div class="flex flex-wrap items-center gap-3 px-4 py-3">
							<div class="min-w-0 flex-1">
								<Label for="plugin-ceiling" class="text-sm font-medium">Maximum per plugin per hour</Label>
								<div class="text-muted-foreground text-xs">Caps notifications from any one plugin. Default 60.</div>
							</div>
							<Input id="plugin-ceiling" type="number" min={1} class="h-8 w-24" value={ceiling} oninput={(e) => (ceiling = e.currentTarget.value)} />
						</div>
					</Card.Root>
				{/if}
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
									<Switch checked={p.consent} aria-label="{p.name} notifications on" onCheckedChange={(v) => setConsent(p, v)} />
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
											<Switch bind:checked={t.enabled} aria-label={t.label} />
										</div>
									{/each}
								</div>
							{/if}
						</Card.Root>
					{/each}
				</div>
			</section>
		{/if}

		<section class="space-y-4">
			<div class="flex items-baseline justify-between gap-3 px-1">
				<h2 class="text-muted-foreground text-xs font-medium tracking-wider uppercase">Events</h2>
				<span class="text-muted-foreground text-xs">{totalOn} of {totalEvents} on</span>
			</div>
			{#each GROUPS as g (g.key)}
				<div class="space-y-1.5">
					<div class="flex items-baseline justify-between gap-3 px-1">
						<h3 class="text-sm font-semibold">{g.title}</h3>
						<span class="text-muted-foreground text-xs">{onCount(g)}</span>
					</div>
					<Card.Root class="gap-0 divide-y py-0">
						{#each g.events.filter(allowed) as e (e.key)}
							{#if s[e.key]}
								<div class="flex flex-col gap-3 px-4 py-3 sm:flex-row sm:flex-wrap sm:items-center sm:gap-x-3 sm:gap-y-2">
									<div class="min-w-0 flex-1">
										<div class="text-sm font-medium">{e.label}</div>
										<div class="text-muted-foreground text-xs">{e.desc}</div>
									</div>
									<div class="flex flex-wrap items-center gap-x-3 gap-y-2">
										{#if admin && e.param}
											<label class="text-muted-foreground flex items-center gap-2 text-xs">{e.param.label}
												<Input type="number" class="h-8 w-24" min={e.param.min} max={e.param.max} value={s[e.key][e.param.name] as number}
													oninput={(ev) => (s[e.key][e.param!.name] = parseFloat(ev.currentTarget.value) || e.param!.def)} /></label>
										{/if}
										{#if admin && e.image}
											<label class="text-muted-foreground flex items-center gap-2 text-xs"><Checkbox bind:checked={s[e.key].image as boolean} /><Camera class="size-3.5" />Include photo</label>
										{/if}
										<Switch bind:checked={s[e.key].enabled} aria-label={e.label} />
									</div>
								</div>
							{/if}
						{/each}
					</Card.Root>
				</div>
			{/each}
		</section>

		<p class="text-muted-foreground px-1 text-xs">
			{admin ? 'Events are sent to the shared channels above, and to your own devices and channels.' : 'These choices are for your own devices and channels. Thresholds and the shared channels are set by an admin. You only hear about printers you have access to.'}
		</p>
		<Button onclick={save} disabled={saving}>{saving ? 'Saving…' : 'Save'}</Button>
	</div>
{/if}
