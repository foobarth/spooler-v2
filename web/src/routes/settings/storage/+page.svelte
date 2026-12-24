<script lang="ts">
	// Settings -> Storage: read-only view of Spooler's data classes, disk free
	// space and whatever storage the visible printers report.
	import { onMount } from 'svelte';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { HardDrive, LoaderCircle, RefreshCw, TriangleAlert } from '@lucide/svelte';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import { formatBytes, formatWhen, hasReportedStorage } from '#lib/spooler/storage.js';
	import type { StorageReport } from '#lib/spooler/models.js';

	let report = $state<StorageReport | null>(null);
	let loading = $state(true);
	let error = $state('');

	async function refresh() {
		loading = true;
		error = '';
		try {
			const r = await fetch('/api/storage');
			if (!r.ok) {
				error = r.status === 403 ? 'You do not have permission to view storage.' : `Could not load storage (HTTP ${r.status}).`;
				return;
			}
			report = await r.json();
		} catch (e) {
			error = `Could not load storage: ${(e as Error).message}`;
		} finally {
			loading = false;
		}
	}
	onMount(refresh);
</script>

<SettingsHeader title="Storage" description="Read-only view of disk space and what Spooler keeps.">
	{#snippet actions()}
		<Button variant="outline" aria-label="Refresh storage" disabled={loading} onclick={refresh}>
			{#if loading}<LoaderCircle class="animate-spin" />{:else}<RefreshCw />{/if}
			<span class="hidden sm:inline">Refresh</span>
		</Button>
	{/snippet}
</SettingsHeader>

<div class="max-w-2xl space-y-4">
	{#if loading && !report}
		<p class="text-muted-foreground flex items-center gap-2 text-sm"><LoaderCircle class="size-4 animate-spin" />Loading…</p>
	{:else if error && !report}
		<Card.Root>
			<Card.Content class="space-y-3 text-sm">
				<p class="text-danger" role="alert">{error}</p>
				<Button variant="secondary" size="sm" onclick={refresh}><RefreshCw />Try again</Button>
			</Card.Content>
		</Card.Root>
	{:else if report}
		{#if error}
			<div class="border-danger/40 bg-danger/15 text-danger flex items-start gap-2 rounded-lg border px-3 py-2 text-sm" role="alert">
				<TriangleAlert class="mt-0.5 size-4 shrink-0" /><span>{error}</span>
			</div>
		{/if}

		<Card.Root>
			<Card.Header>
				<Card.Title class="text-base">Disk space</Card.Title>
				<Card.Description>The filesystem holding Spooler's data folder.</Card.Description>
			</Card.Header>
			<Card.Content class="space-y-3">
				{#if report.low_free}
					<div class="border-warning/40 bg-warning/15 text-warning flex items-start gap-2 rounded-lg border px-3 py-2 text-sm" role="alert">
						<TriangleAlert class="mt-0.5 size-4 shrink-0" />
						<span>Free space is low. Uploads, backups and captures can fail until space is freed.</span>
					</div>
				{/if}
				<dl class="grid grid-cols-1 gap-3 sm:grid-cols-3">
					<div class="rounded-lg border px-3 py-2">
						<dt class="text-muted-foreground text-xs uppercase tracking-wider">Total</dt>
						<dd class="text-lg font-semibold tabular-nums">{formatBytes(report.disk.total_bytes)}</dd>
					</div>
					<div class="rounded-lg border px-3 py-2">
						<dt class="text-muted-foreground text-xs uppercase tracking-wider">Used</dt>
						<dd class="text-lg font-semibold tabular-nums">{formatBytes(report.disk.used_bytes)}</dd>
					</div>
					<div class="rounded-lg border px-3 py-2">
						<dt class="text-muted-foreground text-xs uppercase tracking-wider">Free</dt>
						<dd class="text-lg font-semibold tabular-nums">{formatBytes(report.disk.free_bytes)}</dd>
					</div>
				</dl>
			</Card.Content>
		</Card.Root>

		<Card.Root>
			<Card.Header>
				<Card.Title class="text-base">Spooler files</Card.Title>
				<Card.Description>Files Spooler keeps in its data folder, by class. Nothing is deleted from here.</Card.Description>
			</Card.Header>
			<Card.Content>
				<div class="overflow-x-auto">
					<table class="w-full min-w-[32rem] text-left text-sm">
						<thead class="text-muted-foreground border-b text-xs uppercase tracking-wider">
							<tr>
								<th class="py-2 pr-3 font-medium">Class</th>
								<th class="py-2 pr-3 text-right font-medium">Files</th>
								<th class="py-2 pr-3 text-right font-medium">Size</th>
								<th class="py-2 pr-3 font-medium">Oldest</th>
								<th class="py-2 font-medium">Newest</th>
							</tr>
						</thead>
						<tbody class="divide-y">
							{#each report.classes as c (c.id)}
								<tr>
									<td class="py-2 pr-3">
										<div class="font-medium">{c.label}</div>
										{#if c.unreadable}<div class="text-warning text-xs">{c.unreadable} unreadable</div>{/if}
									</td>
									<td class="py-2 pr-3 text-right tabular-nums">{c.count}</td>
									<td class="py-2 pr-3 text-right tabular-nums">{formatBytes(c.bytes)}</td>
									<td class="text-muted-foreground py-2 pr-3 text-xs tabular-nums">{formatWhen(c.oldest_mtime)}</td>
									<td class="text-muted-foreground py-2 text-xs tabular-nums">{formatWhen(c.newest_mtime)}</td>
								</tr>
							{/each}
						</tbody>
					</table>
				</div>
			</Card.Content>
		</Card.Root>

		<Card.Root>
			<Card.Header>
				<Card.Title class="text-base">Printers</Card.Title>
				<Card.Description>Storage reported by each printer you can see. A printer that cannot report it says so instead of showing zero.</Card.Description>
			</Card.Header>
			<Card.Content class="space-y-3">
				{#if report.printers.length === 0}
					<p class="text-muted-foreground text-sm">No printers configured.</p>
				{:else}
					<div class="divide-y rounded-lg border text-sm">
						{#each report.printers as p (p.id)}
							<div class="space-y-2 px-3 py-3">
								<div class="flex flex-wrap items-center gap-2">
									<span class="font-medium">{p.name}</span>
									<Badge variant="secondary">{p.type}</Badge>
								</div>
								{#if hasReportedStorage(p.storage)}
									<dl class="grid grid-cols-2 gap-x-4 gap-y-1 text-xs sm:grid-cols-4">
										<div><dt class="text-muted-foreground">Total</dt><dd class="tabular-nums">{p.storage.total_bytes === null ? 'Unknown' : formatBytes(p.storage.total_bytes)}</dd></div>
										<div><dt class="text-muted-foreground">Used</dt><dd class="tabular-nums">{p.storage.used_bytes === null ? 'Unknown' : formatBytes(p.storage.used_bytes)}</dd></div>
										<div><dt class="text-muted-foreground">Free</dt><dd class="tabular-nums">{p.storage.free_bytes === null ? 'Unknown' : formatBytes(p.storage.free_bytes)}</dd></div>
										<div><dt class="text-muted-foreground">Files</dt><dd class="tabular-nums">{p.storage.file_count === null ? 'Unknown' : p.storage.file_count}</dd></div>
									</dl>
								{:else}
									<p class="text-muted-foreground text-xs">Not reported by this printer.</p>
								{/if}
							</div>
						{/each}
					</div>
				{/if}
			</Card.Content>
		</Card.Root>

		<p class="text-muted-foreground flex items-start gap-2 text-xs">
			<HardDrive class="mt-0.5 size-3.5 shrink-0" />
			Read-only overview: this page does not delete or clean up files.
		</p>
	{/if}
</div>
