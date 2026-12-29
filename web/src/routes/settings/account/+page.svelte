<script lang="ts">
	// Account: the signed-in user's password and sessions on this Spooler.
	import { onMount } from 'svelte';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { LoaderCircle } from '@lucide/svelte';
	import { toast } from 'svelte-sonner';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import { ask } from '#lib/spooler/confirm.svelte.js';
	import { signOut } from '#lib/spooler/account.js';
	import type { MeProfile } from '#lib/spooler/api-types.js';

	let current = $state('');
	let pw = $state('');
	let pw2 = $state('');
	let saving = $state(false);
	let me = $state<Pick<MeProfile, 'user' | 'sessions'> | null>(null);
	let loadError = $state(false);

	async function load() {
		loadError = false;
		const r = await fetch('/api/me').catch(() => null);
		if (r?.ok) {
			const d = await r.json();
			me = { user: d.user ?? null, sessions: d.sessions ?? 0 };
		} else loadError = true;
	}
	onMount(load);

	async function save(e: SubmitEvent) {
		e.preventDefault();
		if (!current) return toast.error('Enter your current password');
		if (pw.length < 8) return toast.error('Password must be at least 8 characters');
		if (pw !== pw2) return toast.error('Passwords do not match');
		saving = true;
		const r = await fetch('/api/change-password', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ current_password: current, password: pw }) }).catch(() => null);
		saving = false;
		if (r?.ok) {
			toast('Password updated');
			current = '';
			pw = '';
			pw2 = '';
		} else toast.error((await r?.json().catch(() => ({})))?.error || 'Failed to update password');
	}

	async function signOutOthers() {
		if (!(await ask({ title: 'Sign out on all your other devices and browsers?', description: 'You stay signed in here.', action: 'Sign out the others' }))) return;
		const r = await fetch('/api/me/sign-out-others', { method: 'POST' }).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		if (!r?.ok) return toast.error(d?.error || 'Could not sign out the others');
		toast(`Signed out on ${d.signed_out} other device${d.signed_out === 1 ? '' : 's'}`);
		load();
	}
</script>

<SettingsHeader title="Account" description="Your sign-in and sessions on this Spooler." />

<div class="max-w-2xl space-y-6">
	<section class="space-y-2">
		<h2 class="text-muted-foreground px-1 text-xs font-medium tracking-wider uppercase">Password</h2>
		<Card.Root class="gap-0 py-0">
			<form onsubmit={save}>
				<Card.Content class="space-y-4 py-4">
					<div class="space-y-1.5"><Label for="current-pw">Current password</Label><Input id="current-pw" type="password" autocomplete="current-password" bind:value={current} /><p class="text-muted-foreground text-xs">Required to confirm it is you.</p></div>
					<div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
						<div class="space-y-1.5"><Label for="pw">New password</Label><Input id="pw" type="password" autocomplete="new-password" minlength={8} bind:value={pw} /><p class="text-muted-foreground text-xs">At least 8 characters.</p></div>
						<div class="space-y-1.5"><Label for="pw2">Confirm new password</Label><Input id="pw2" type="password" autocomplete="new-password" bind:value={pw2} /></div>
					</div>
				</Card.Content>
				<Card.Footer class="border-t px-4 py-3">
					<Button type="submit" size="sm" disabled={saving}>Change password</Button>
				</Card.Footer>
			</form>
		</Card.Root>
	</section>

	<section class="space-y-2">
		<div class="flex items-baseline justify-between gap-3 px-1">
			<h2 class="text-muted-foreground text-xs font-medium tracking-wider uppercase">Signed in</h2>
			{#if me?.sessions && me.sessions > 1}<span class="text-muted-foreground text-xs">{me.sessions} sessions</span>{/if}
		</div>
		<Card.Root class="gap-0 py-0">
			<Card.Content class="flex items-center gap-3 py-3 text-sm">
				{#if loadError}
					<span class="text-danger">Could not load your sessions.</span>
				{:else if !me}
					<LoaderCircle class="text-muted-foreground size-4 animate-spin" /><span class="text-muted-foreground">Loading…</span>
				{:else}
					<div class="min-w-0 flex-1">
						<div class="font-medium">{me.user ?? 'Signed out'}</div>
						<div class="text-muted-foreground text-xs">
							{#if me.sessions > 1}Signed in on {me.sessions} devices or browsers
							{:else if me.user}Signed in only here
							{:else}No active session{/if}
						</div>
					</div>
					{#if me.user}
						{#if me.sessions > 1}
							<Button size="sm" variant="secondary" onclick={signOutOthers}>Sign out the others</Button>
						{:else}
							<Button size="sm" variant="secondary" onclick={signOut}>Sign out</Button>
						{/if}
					{/if}
				{/if}
			</Card.Content>
		</Card.Root>
	</section>
</div>
