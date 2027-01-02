<script lang="ts">
	// One shared or personal notification destination: flat card, compact fields,
	// explicit credential sharing, test, save and delete.
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { resolve } from '$app/paths';
	import { toast } from 'svelte-sonner';
	import { ask } from './confirm.svelte.js';
	import { destinationClearKeys, initialDestinationForm, serializeDestinationValues, type DestinationFormValue } from './destination-card.js';
	import type { NotificationChannelField as Field, NotificationDestination } from './api-types.js';

	let { destination, admin = false, onchanged }: {
		destination: NotificationDestination;
		admin?: boolean;
		onchanged: () => void | Promise<void>;
	} = $props();

	type Cond = { field: string; equals?: unknown; in?: unknown[] };

	const base = $derived(admin ? '/api/destinations' : '/api/my-destinations');
	const borrowing = $derived(!admin && !!destination.use_shared_credentials);
	let form = $state<Record<string, DestinationFormValue>>({});
	let clears = $state<string[]>([]);
	let busy = $state<string | null>(null);
	let testResult = $state<{ ok: boolean; message: string } | null>(null);
	let edited = $state<Record<string, true>>({});
	let renaming = $state(false);
	let nameDraft = $state('');
	let lastId = '';
	let rev = $state(0);

	function markEdited(key: string) {
		edited = { ...edited, [key]: true };
	}

	$effect(() => {
		const d = destination;
		void (d.fields ?? []).map((f) => `${f.key}:${f.set}:${f.borrowed}:${f.value}`);
		if (d.id !== lastId) {
			lastId = d.id;
			form = initialDestinationForm(d.fields ?? []);
			clears = [];
			edited = {};
			testResult = null;
			renaming = false;
			nameDraft = d.name;
			return;
		}
		if (!renaming) nameDraft = d.name;
		// Refresh fields the user has not edited (including hidden borrowed ones), while
		// keeping their own drafts for edited or cleared fields across list reloads.
		const fresh = initialDestinationForm(d.fields ?? []);
		for (const key of Object.keys(fresh)) {
			if (!edited[key] && !clears.includes(key)) form[key] = fresh[key];
		}
	});

	function visible(f: Field): boolean {
		return (f.visible_if ?? []).every((raw) => {
			const c = raw as Cond;
			const value = form[c.field];
			return c.in !== undefined ? c.in.includes(value) : value === c.equals;
		});
	}
	const shown = $derived((destination.fields ?? []).filter((f) =>
		visible(f) && !(borrowing && f.shareable)));

	const stateLabel = $derived(
		destination.state === 'on' ? 'On'
			: destination.state === 'unavailable' ? 'Unavailable'
				: destination.state === 'unconfigured' ? 'Not set up'
					: destination.state === 'off' ? 'Off' : destination.state
	);

	async function patch(body: Record<string, unknown>): Promise<boolean> {
		busy = 'save';
		try {
			let res = await fetch(`${base}/${encodeURIComponent(destination.id)}`, {
				method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
			}).catch(() => null);
			let data = await res?.json().catch(() => ({}));
			if (res?.status === 409 && data?.borrowers && !body.confirm_borrowers) {
				const extra = data.commands?.length ? ' Telegram commands will stop too.' : '';
				const ok = await ask({
					title: `Change sharing for ${destination.name}?`,
					description: `${data.borrowers} personal destination${data.borrowers === 1 ? '' : 's'} use these credentials and will become not configured.${extra}`,
					action: 'Continue', destructive: true
				});
				if (!ok) return false;
				res = await fetch(`${base}/${encodeURIComponent(destination.id)}`, {
					method: 'PATCH', headers: { 'Content-Type': 'application/json' },
					body: JSON.stringify({ ...body, confirm_borrowers: true })
				}).catch(() => null);
				data = await res?.json().catch(() => ({}));
			}
			if (!res?.ok) {
				rev += 1;
				toast.error(data?.error || 'Could not save');
				await onchanged();
				return false;
			}
			toast('Saved');
			await onchanged();
			return true;
		} finally {
			busy = null;
		}
	}

	async function save() {
		const fields = destination.fields ?? [];
		const values = serializeDestinationValues(fields, form, borrowing, edited);
		const clearKeys = destinationClearKeys(fields, clears, borrowing);
		const sent = new Set([...Object.keys(values), ...clearKeys]);
		const ok = await patch({ values, clear: clearKeys });
		if (ok) {
			// Fields hidden while borrowing stay unsaved until borrowing is off again.
			const next = { ...edited };
			for (const key of sent) delete next[key];
			edited = next;
			clears = clears.filter((key) => !sent.has(key));
		}
	}

	function startRename() {
		nameDraft = destination.name;
		renaming = true;
	}

	async function saveName() {
		const next = nameDraft.trim();
		if (!next) return void toast.error('Give the destination a name');
		if (await patch({ name: next })) renaming = false;
	}

	async function toggleShare(next: boolean) {
		const body: Record<string, unknown> = { share_credentials: next };
		if (!next && (destination.borrowers ?? 0) > 0) {
			const extra = destination.commands_used_by?.length ? ' Telegram commands will stop too.' : '';
			const ok = await ask({
				title: `Stop sharing ${destination.transport_label} credentials?`,
				description: `${destination.borrowers} personal destination${destination.borrowers === 1 ? '' : 's'} will become not configured.${extra}`,
				action: 'Turn off sharing', destructive: true
			});
			if (!ok) return;
			body.confirm_borrowers = true;
		}
		await patch(body);
	}

	async function test() {
		busy = 'test';
		testResult = null;
		try {
			const res = await fetch(`${base}/${encodeURIComponent(destination.id)}/test`, { method: 'POST' }).catch(() => null);
			const data = await res?.json().catch(() => ({}));
			testResult = { ok: !!data?.ok, message: String(data?.message || data?.error || (res?.ok ? 'Sent' : 'Failed')) };
			if (testResult.ok) toast(testResult.message); else toast.error(testResult.message);
		} finally {
			busy = null;
		}
	}

	async function remove() {
		const warnings: string[] = [];
		if ((destination.borrowers ?? 0) > 0) {
			warnings.push(`${destination.borrowers} personal destination${destination.borrowers === 1 ? '' : 's'} use these credentials and will become not configured.`);
		}
		if (destination.commands_used_by?.length) warnings.push('Telegram commands will stop.');
		const ok = await ask({
			title: `Delete ${destination.name}?`,
			description: warnings.length ? warnings.join(' ') : 'Its settings and secrets will be removed.',
			action: 'Delete', destructive: true
		});
		if (!ok) return;
		busy = 'delete';
		try {
			let confirmed = (destination.borrowers ?? 0) > 0;
			const del = () => fetch(`${base}/${encodeURIComponent(destination.id)}${confirmed ? '?confirm_borrowers=1' : ''}`, { method: 'DELETE' }).catch(() => null);
			let res = await del();
			let data = await res?.json().catch(() => ({}));
			if (res?.status === 409 && data?.borrowers && !confirmed) {
				const extra = data.commands?.length ? ' Telegram commands will stop too.' : '';
				const proceed = await ask({
					title: `Delete ${destination.name}?`,
					description: `${data.borrowers} personal destination${data.borrowers === 1 ? '' : 's'} use these credentials and will become not configured.${extra}`,
					action: 'Delete', destructive: true
				});
				if (!proceed) return;
				confirmed = true;
				res = await del();
				data = await res?.json().catch(() => ({}));
			}
			if (!res?.ok) return void toast.error(data?.error || 'Could not delete the destination');
			toast('Destination deleted');
			await onchanged();
		} finally {
			busy = null;
		}
	}
</script>

<Card.Root class="gap-0 py-0">
	<div class="flex flex-wrap items-center gap-3 px-4 py-3">
		<div class="min-w-0 flex-1">
			{#if renaming}
				<form class="flex min-w-0 flex-wrap items-center gap-2" onsubmit={(e) => { e.preventDefault(); saveName(); }}>
					<Input aria-label="Destination name" class="h-8 min-w-0 flex-1" maxlength={80} bind:value={nameDraft} />
					<Button size="sm" type="submit" disabled={busy !== null}>Save name</Button>
					<Button size="sm" type="button" variant="secondary" onclick={() => { renaming = false; nameDraft = destination.name; }}>Cancel</Button>
				</form>
			{:else}
				<div class="flex flex-wrap items-center gap-2">
					<span class="text-sm font-medium break-words">{destination.name}</span>
					<Button size="sm" variant="ghost" class="h-6 px-1.5 text-xs" disabled={busy !== null} onclick={startRename}>Rename</Button>
					<Badge variant="secondary">{destination.transport_label}</Badge>
					<span class="text-xs {destination.state === 'unconfigured' || destination.state === 'unavailable' ? 'text-warning' : 'text-muted-foreground'}">{stateLabel}</span>
				</div>
			{/if}
			{#if destination.reason}<p class="text-warning mt-0.5 text-xs">{destination.reason}</p>{/if}
			{#if destination.borrowers}<p class="text-muted-foreground mt-0.5 text-xs">{destination.borrowers} personal destination{destination.borrowers === 1 ? '' : 's'} use these credentials.</p>{/if}
		</div>
		{#key rev}<Switch checked={destination.enabled} disabled={busy !== null} aria-label="{destination.name} on" onCheckedChange={(v) => patch({ enabled: v })} />{/key}
	</div>

	{#if destination.transport === 'mqtt'}
		<p class="text-muted-foreground border-t px-4 py-3 text-xs">
			Uses the broker from <a class="underline" href={resolve('/settings/mqtt')}>Settings → MQTT</a>. Notifications publish JSON on <code>spooler/notification</code> with the picture on <code>spooler/notification/image</code>.
		</p>
	{/if}

	{#if admin && destination.share_credentials_supported}
		<div class="flex items-center gap-4 border-t px-4 py-3">
			<div class="min-w-0 flex-1">
				<Label for="share-{destination.id}" class="text-sm font-normal">Share credentials with personal destinations</Label>
				<p class="text-muted-foreground text-xs">Lets people borrow reusable credentials for this transport; their own target fields stay theirs.</p>
			</div>
			<Switch id="share-{destination.id}" checked={destination.share_credentials} disabled={busy !== null} onCheckedChange={toggleShare} />
		</div>
	{/if}

	{#if !admin && destination.share_credentials_supported}
		<div class="flex items-center gap-4 border-t px-4 py-3">
			<div class="min-w-0 flex-1">
				<Label for="use-shared-{destination.id}" class="text-sm font-normal">Use configured {destination.transport_label}</Label>
				<p class="text-muted-foreground text-xs">
					{#if destination.shared_credentials_available}Borrows the shared credentials; your own target fields stay yours.
					{:else if destination.use_shared_credentials}Shared credentials are unavailable — turn this off to enter your own credentials.
					{:else}An admin must share {destination.transport_label} credentials first.{/if}
				</p>
			</div>
			<Switch id="use-shared-{destination.id}" checked={destination.use_shared_credentials}
				disabled={busy !== null || (!destination.use_shared_credentials && !destination.shared_credentials_available)}
				onCheckedChange={(v) => patch({ use_shared_credentials: v })} />
		</div>
	{/if}

	{#if shown.length}
		<div class="grid grid-cols-1 gap-x-4 gap-y-3 border-t px-4 py-4 sm:grid-cols-2">
			{#each shown as f (f.key)}
				{@const single = shown.length === 1}
				{#if f.type === 'bool'}
					<div class="flex items-center justify-between gap-4 sm:col-span-2">
						<div class="min-w-0 flex-1">
							<Label for="d-{destination.id}-{f.key}" class="font-normal">{f.label}</Label>
							{#if f.help}<p class="text-muted-foreground text-xs">{f.help}</p>{/if}
						</div>
						<Switch id="d-{destination.id}-{f.key}" checked={!!form[f.key]} onCheckedChange={(v) => { form[f.key] = v; markEdited(f.key); }} />
					</div>
				{:else}
					<div class="space-y-1.5 {single ? 'sm:col-span-2' : ''}">
						<div class="flex flex-wrap items-baseline gap-x-2">
							<Label for="d-{destination.id}-{f.key}" class="font-normal">{f.label}</Label>
							{#if f.required}<span class="text-muted-foreground text-xs" aria-hidden="true">*</span>{/if}
							{#if f.shareable}<span class="text-muted-foreground text-3xs">Shareable</span>{/if}
						</div>
						<div class="flex gap-2">
							{#if f.type === 'choice'}
								<select id="d-{destination.id}-{f.key}" class="border-input bg-background h-9 w-full min-w-0 rounded-md border px-2 text-sm"
									value={String(form[f.key] ?? '')} onchange={(e) => { form[f.key] = e.currentTarget.value; markEdited(f.key); }}>
									{#if !f.required}<option value="">—</option>{/if}
									{#each f.choices ?? [] as c (c)}<option value={c}>{c}</option>{/each}
								</select>
							{:else}
								<Input id="d-{destination.id}-{f.key}" class="min-w-0 flex-1" autocomplete="off"
									type={f.secret ? 'password' : f.type === 'int' ? 'number' : f.type === 'float' ? 'number' : f.type === 'url' ? 'url' : 'text'}
									min={f.min ?? undefined} max={f.max ?? undefined} step={f.type === 'float' ? 'any' : undefined}
									placeholder={f.secret ? (f.set && !clears.includes(f.key) ? '•••• (leave blank to keep)' : 'Not set') : (f.placeholder || '')}
									value={String(form[f.key] ?? '')}
									oninput={(e) => {
										form[f.key] = e.currentTarget.value;
										markEdited(f.key);
										if (e.currentTarget.value) clears = clears.filter((k) => k !== f.key);
									}} />
							{/if}
							{#if f.secret && f.set && !clears.includes(f.key)}
								<Button size="sm" variant="secondary" onclick={() => { clears = [...clears, f.key]; form[f.key] = ''; markEdited(f.key); }}>Remove</Button>
							{/if}
						</div>
						{#if f.secret && f.error}<p class="text-danger text-xs">{f.error}</p>{/if}
						{#if f.borrowed}<p class="text-muted-foreground text-xs">Using the shared setting.</p>
						{:else if f.shareable && f.fallback_set && !admin && destination.use_shared_credentials}<p class="text-muted-foreground text-xs">Blank uses the shared setting.</p>{/if}
						{#if f.help}<p class="text-muted-foreground text-xs">{f.help}</p>{/if}
					</div>
				{/if}
			{/each}
		</div>
	{/if}

	<div class="flex flex-wrap items-center gap-2 border-t px-4 py-3">
		<Button size="sm" variant="ghost" class="text-danger hover:text-danger/80" disabled={busy !== null} onclick={remove}>Delete</Button>
		<Button size="sm" variant="secondary" disabled={busy !== null} onclick={test}>{busy === 'test' ? 'Sending…' : 'Send test'}</Button>
		{#if testResult}<span class="text-xs {testResult.ok ? 'text-success' : 'text-danger'}">{testResult.message}</span>{/if}
		<Button size="sm" class="ml-auto" disabled={busy !== null} onclick={save}>{busy === 'save' ? 'Saving…' : 'Save'}</Button>
	</div>
</Card.Root>
