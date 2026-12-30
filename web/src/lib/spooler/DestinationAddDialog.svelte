<script lang="ts">
	// Add a named notification destination on Shared destinations or Notifications.
	import * as Dialog from '#lib/components/ui/dialog/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { toast } from 'svelte-sonner';
	import type { NotificationTransport } from './api-types.js';

	let { open = $bindable(false), transports, admin = false, oncreated }: {
		open?: boolean;
		transports: NotificationTransport[];
		admin?: boolean;
		oncreated: () => void | Promise<void>;
	} = $props();

	const choices = $derived(transports.filter((t) => (admin
		? (t.scopes ?? []).includes('shared') && t.key !== 'webpush'
		: (t.scopes ?? []).includes('personal') && t.key !== 'webpush')));
	let transport = $state('');
	let name = $state('');
	let saving = $state(false);

	$effect(() => {
		if (!open) return;
		if (!choices.some((t) => t.key === transport)) transport = choices[0]?.key ?? '';
	});

	async function create(e: SubmitEvent) {
		e.preventDefault();
		if (!transport) return toast.error('Pick a transport first');
		if (!name.trim()) return toast.error('Give the destination a name');
		saving = true;
		try {
			const res = await fetch(admin ? '/api/destinations' : '/api/my-destinations', {
				method: 'POST', headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ transport, name: name.trim() })
			}).catch(() => null);
			const data = await res?.json().catch(() => ({}));
			if (!res?.ok) return void toast.error(data?.error || 'Could not add the destination');
			toast('Destination added');
			name = '';
			open = false;
			await oncreated();
		} finally {
			saving = false;
		}
	}
</script>

<Dialog.Root bind:open>
	<Dialog.Content class="sm:max-w-md">
		<Dialog.Header>
			<Dialog.Title>Add destination</Dialog.Title>
			<Dialog.Description>Choose a transport and give this destination a name. You can configure it after adding.</Dialog.Description>
		</Dialog.Header>
		<form class="space-y-4" onsubmit={create}>
			<div class="space-y-1.5">
				<Label for="dest-transport">Transport</Label>
				{#if choices.length}
					<select id="dest-transport" bind:value={transport} class="border-input bg-background h-9 w-full rounded-md border px-2 text-sm">
						{#each choices as t (t.key)}<option value={t.key}>{t.label}</option>{/each}
					</select>
				{:else}
					<p class="text-muted-foreground text-xs">No enabled transport is available for new destinations. Enable one under Settings → Plugins.</p>
				{/if}
			</div>
			<div class="space-y-1.5">
				<Label for="dest-name">Name</Label>
				<Input id="dest-name" maxlength={80} placeholder="e.g. Workshop alerts" bind:value={name} />
			</div>
			<Dialog.Footer class="gap-2">
				<Button type="button" variant="secondary" onclick={() => (open = false)}>Cancel</Button>
				<Button type="submit" disabled={saving || !choices.length}>{saving ? 'Adding…' : 'Add'}</Button>
			</Dialog.Footer>
		</form>
	</Dialog.Content>
</Dialog.Root>
