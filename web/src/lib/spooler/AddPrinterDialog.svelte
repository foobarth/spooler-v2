<script lang="ts">
	// Add a printer: scan the network, or enter it by hand. Like the printers
	// panel in the previous interface; ws_handler.py checks printers.manage.
	import * as Dialog from '#lib/components/ui/dialog/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Separator } from '#lib/components/ui/separator/index.js';
	import { toast } from 'svelte-sonner';
	import { Search, Plus, LoaderCircle } from '@lucide/svelte';
	import { untrack } from 'svelte';
	import { live } from './live.svelte';
	import { autoPick, type DiscoveredPrinter } from './discovery';
	import { accessCodeHint, accessCodeLabel, typeEnabled, typeLabel, typeShowsAccessCode } from './printer-types';

	let name = $state('');
	let ip = $state('');
	let type = $state('');
	let code = $state('');
	let picked = $state('');
	let touched = $state(false);
	const needsKey = $derived(typeShowsAccessCode(live.printerTypes, type));
	const keyLabel = $derived(accessCodeLabel(live.printerTypes, type));
	const keyHint = $derived(accessCodeHint(live.printerTypes, type));
	const driverDisabled = $derived(live.printerTypes.some((t) => t.type === type) && !typeEnabled(live.printerTypes, type));

	let codeInput = $state<HTMLInputElement | null>(null);

	const keyOf = (d: DiscoveredPrinter) => `${d.type}|${d.ip}`;

	function choose(d: DiscoveredPrinter) {
		touched = true;
		picked = keyOf(d);
		name = d.name;
		ip = d.ip;
		type = d.type;
		code = '';
		if (typeShowsAccessCode(live.printerTypes, d.type)) setTimeout(() => codeInput?.focus(), 100);
	}

	function close() {
		live.addPrinter = null;
		live.discovered = [];
	}

	$effect(() => {
		const a = live.addPrinter;
		if (!a) return;
		name = a.name ?? '';
		ip = a.ip ?? '';
		void live.loadPrinterTypes();
		const fallback = untrack(() => live.printerTypes[0]?.type ?? '');
		type = a.type ?? fallback;
		code = '';
		picked = '';
		touched = !!(a.name || a.ip || a.type);
		live.discovered = [];
		if (a.scan) live.discover();
		if (a.ip && untrack(() => typeShowsAccessCode(live.printerTypes, a.type ?? fallback))) {
			setTimeout(() => codeInput?.focus(), 100);
		}
	});
	$effect(() => {
		const types = live.printerTypes;
		if (!live.addPrinter || !types.length) return;
		if (!types.some((t) => t.type === type)) type = types[0].type;
	});
	$effect(() => {
		const found = live.discovered;
		if (!found.length) {
			picked = '';
			return;
		}
		const pick = autoPick(found, untrack(() => picked), untrack(() => touched));
		if (pick) untrack(() => choose(pick));
	});

	function add() {
		if (!ip.trim()) return toast.error('Enter an IP address');
		live.send({ action: 'add_printer', ip: ip.trim(), name: name.trim() || undefined, printer_type: type, access_code: code.trim() });
		live.addPrinter = null;
		live.discovered = [];
	}
</script>

<Dialog.Root open={!!live.addPrinter} onOpenChange={(o) => !o && close()}>
	<Dialog.Content class="sm:max-w-md">
		<Dialog.Header>
			<Dialog.Title>Add printer</Dialog.Title>
		</Dialog.Header>

		<div class="space-y-2">
			<div class="text-muted-foreground text-xs font-medium uppercase tracking-wider">Discover on network</div>
			<Button variant="secondary" class="w-full" disabled={live.scanning} onclick={() => live.discover()}>
				{#if live.scanning}<LoaderCircle class="animate-spin" />Scanning…{:else}<Search />Scan for printers{/if}
			</Button>
			<p class="text-muted-foreground text-xs">Finds printers on your local network through the enabled driver plugins. Choose one below, then confirm with Add printer.</p>
			{#if live.discovered.length}
				<div class="space-y-1.5" aria-label="Printers found">
					{#each live.discovered as d (`${d.type}|${d.ip}`)}
						{@const key = keyOf(d)}
						<Button
							type="button"
							variant={picked === key ? 'default' : 'secondary'}
							class="h-auto w-full flex-col items-start gap-0.5 px-3 py-2 text-left"
							aria-pressed={picked === key}
							onclick={() => choose(d)}
						>
							<span class="text-sm font-medium">{d.name}</span>
							<span class="text-xs opacity-80">{typeLabel(live.printerTypes, d.type)} · {d.ip}</span>
						</Button>
					{/each}
				</div>
			{/if}
		</div>

		<Separator />

		<form class="space-y-3" onsubmit={(e) => { e.preventDefault(); add(); }}>
			<div class="text-muted-foreground text-xs font-medium uppercase tracking-wider">Add manually</div>
			<div class="space-y-1.5"><Label for="ap-name">Name</Label><Input id="ap-name" placeholder="Printer name" bind:value={name} oninput={() => (touched = true)} /></div>
			<div class="space-y-1.5"><Label for="ap-ip">IP address</Label><Input id="ap-ip" placeholder="192.168.1.100" bind:value={ip} oninput={() => (touched = true)} /></div>
			<div class="space-y-1.5">
				<Label for="ap-type">Printer type</Label>
				<select id="ap-type" bind:value={type} onchange={() => (touched = true)} class="border-input bg-background h-9 w-full rounded-md border px-3 text-sm">
					{#each live.printerTypes as t (t.type)}<option value={t.type}>{t.name}</option>{/each}
				</select>
				{#if driverDisabled}
					<p class="text-muted-foreground text-xs">This driver plugin will be enabled when you add the printer.</p>
				{/if}
			</div>
			{#if needsKey}
				<div class="space-y-1.5"><Label for="ap-code">{keyLabel}</Label><Input id="ap-code" type="password" maxlength={64} placeholder={keyHint} bind:value={code} bind:ref={codeInput} oninput={() => (touched = true)} /></div>
			{/if}
			<Dialog.Footer>
				<Button type="submit"><Plus />Add printer</Button>
			</Dialog.Footer>
		</form>
	</Dialog.Content>
</Dialog.Root>
