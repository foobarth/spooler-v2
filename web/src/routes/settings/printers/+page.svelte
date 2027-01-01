<script lang="ts">
	// Printers: add, edit and remove, as the current settings page's printers
	// page (the previous interface). The server checks printers.manage.
	import * as Card from '#lib/components/ui/card/index.js';
	import * as Dialog from '#lib/components/ui/dialog/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { onMount } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { resolve } from '$app/paths';
	import { Plus, Search, Pencil, Zap } from '@lucide/svelte';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import FeaturePanel from '#lib/spooler/FeaturePanel.svelte';
	import AddPrinterDialog from '#lib/spooler/AddPrinterDialog.svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import { WARNING_BADGE } from '#lib/spooler/badges.js';
	import { ask } from '#lib/spooler/confirm.svelte.js';
	import { accessCodeHint, accessCodeLabel, typeExperimental, typeHasCapability, typeLabel, typeShowsAccessCode } from '#lib/spooler/printer-types.js';
	const printers = $derived(Object.values(live.printers).sort((a, b) => a.name.localeCompare(b.name)));
	const canManage = $derived(live.perms.includes('printers.manage'));
	const canManageButtons = $derived(live.enabled('webhook_buttons') && live.perms.includes('settings.manage'));
	const buttonsFor = (printerId: string) => (canManageButtons ? live.buttons.filter((b) => b.placement === printerId) : []);

	let editId = $state<string | null>(null);
	const p = $derived(editId ? live.printers[editId] : undefined);
	let name = $state('');
	let ip = $state('');
	let code = $state('');
	let autoLight = $state(false);
	$effect(() => {
		const x = editId ? live.printers[editId] : undefined;
		if (!x) return;
		name = x.name;
		ip = x.ip ?? '';
		code = '';
		autoLight = !!x.auto_light;
	});
	const needsKey = $derived(!!p && typeShowsAccessCode(live.printerTypes, p.printer_type));
	const codeLabel = $derived(p ? accessCodeLabel(live.printerTypes, p.printer_type) : 'Access code');
	const codeHint = $derived(p ? accessCodeHint(live.printerTypes, p.printer_type) : '');
	// Automatic light applies to the printers that have a light Spooler can switch.
	const lightOption = $derived(!!p && ((p.capabilities ?? []).includes('light') || typeHasCapability(live.printerTypes, p.printer_type, 'light')));

	function save(e: SubmitEvent) {
		e.preventDefault();
		if (!p) return;
		if (!ip.trim()) return toast.error('IP address is required');
		if (!name.trim()) return toast.error('Enter a printer name');
		live.send({ action: 'update_printer', printer_id: p.id, name: name.trim(), ip: ip.trim(), access_code: code.trim(), auto_light: autoLight });
		editId = null;
	}
	onMount(() => { void live.loadPrinterTypes(); });

	async function remove() {
		if (!p) return;
		if (!(await ask({ title: `Remove ${p.name}?`, description: 'Its buttons on the card go with it.', action: 'Remove', destructive: true }))) return;
		live.send({ action: 'remove_printer', printer_id: p.id });
		editId = null;
	}
</script>

<SettingsHeader title="Printers" description="Add, edit and remove printers.">
	{#snippet actions()}
		{#if canManage}
			<div class="flex gap-2">
				<Button variant="outline" aria-label="Scan" disabled={live.scanning} onclick={() => (live.addPrinter = { scan: true })}><Search /><span class="hidden sm:inline">Scan</span></Button>
				<Button aria-label="Add printer" onclick={() => (live.addPrinter = {})}><Plus /><span class="hidden sm:inline">Add printer</span></Button>
			</div>
		{/if}
	{/snippet}
</SettingsHeader>

<div class="mb-4"><FeaturePanel keys={['advanced_control']} /></div>

<Card.Root class="max-w-2xl gap-0 divide-y py-0">
	{#each printers as x (x.id)}
		<div id="printer-{encodeURIComponent(x.id)}" class="flex scroll-mt-6 items-center gap-3 px-4 py-3">
			<span class="size-2 shrink-0 rounded-full {x.connected ? 'bg-info' : 'bg-muted-foreground'}"></span>
			<div class="min-w-0 flex-1">
				<div class="text-sm font-medium">{x.name}</div>
				<div class="text-muted-foreground flex flex-wrap items-center gap-1.5 text-xs">
					<span>{x.ip} · {typeLabel(live.printerTypes, x.printer_type)}</span>
					{#if typeExperimental(live.printerTypes, x.printer_type)}<Badge variant="secondary" class={WARNING_BADGE}>Experimental</Badge>{/if}
				</div>
				{#each buttonsFor(x.id) as b (b.id)}
					<a href="{resolve('/settings/buttons')}#button-{encodeURIComponent(b.id)}" class="text-primary-ink mt-1 inline-flex items-center gap-1 text-xs hover:underline"><Zap class="size-4" />{b.label || 'Button'}</a>
				{/each}
			</div>
			{#if canManage}<Button size="sm" variant="secondary" onclick={() => (editId = x.id)}><Pencil />Edit</Button>{/if}
		</div>
	{:else}
		<p class="text-muted-foreground px-4 py-6 text-sm">No printers added yet.</p>
	{/each}
</Card.Root>

<Dialog.Root open={!!p} onOpenChange={(o) => !o && (editId = null)}>
	<Dialog.Content class="sm:max-w-md">
		<Dialog.Header><Dialog.Title>Edit printer</Dialog.Title></Dialog.Header>
		<form class="space-y-3" onsubmit={save}>
			<div class="space-y-1.5"><Label for="ep-name">Name</Label><Input id="ep-name" bind:value={name} /></div>
			<div class="space-y-1.5"><Label for="ep-ip">IP address</Label><Input id="ep-ip" bind:value={ip} /></div>
			<div class="space-y-1.5">
				<Label>Printer type</Label>
				<p class="text-muted-foreground flex flex-wrap items-center gap-1.5 text-sm">
					<span>{p ? typeLabel(live.printerTypes, p.printer_type) : ''}</span>
					{#if p && typeExperimental(live.printerTypes, p.printer_type)}<Badge variant="secondary" class={WARNING_BADGE}>Experimental</Badge>{/if}
				</p>
			</div>
			{#if needsKey && p}
				<div class="space-y-1.5">
					<Label for="ep-code">{codeLabel}</Label>
					<Input id="ep-code" type="password" maxlength={64} bind:value={code}
						placeholder={p.has_access_code ? 'Leave blank to keep current' : (codeHint || codeLabel)} />
				</div>
			{/if}
			{#if lightOption}
				<div class="flex items-center justify-between gap-3 rounded-lg border p-3">
					<div><div class="text-sm font-medium">Automatic light</div><div class="text-muted-foreground text-xs">On when a print starts, off when it ends</div></div>
					<Switch bind:checked={autoLight} aria-label="Automatic light" />
				</div>
			{/if}
			<Dialog.Footer class="gap-2 sm:justify-between">
				<Button type="button" variant="ghost" class="text-danger hover:text-danger/80" onclick={remove}>Remove printer</Button>
				<Button type="submit">Save</Button>
			</Dialog.Footer>
		</form>
	</Dialog.Content>
</Dialog.Root>

<AddPrinterDialog />
