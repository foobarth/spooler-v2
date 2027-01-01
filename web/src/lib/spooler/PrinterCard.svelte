<script lang="ts">
	import * as Card from '#lib/components/ui/card/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Progress } from '#lib/components/ui/progress/index.js';
	import Reel from './Reel.svelte';
	import Controls from './Controls.svelte';
	import PluginItem from './PluginItem.svelte';
	import { pluginUi } from './plugin-ui.svelte';
	import { Layers, Spool as SpoolIcon, Gauge, VideoOff, TriangleAlert, Wrench, Lightbulb, CalendarClock, Clock, Bug, CirclePause, Palette, CircleCheck, EyeOff } from '@lucide/svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import type { Printer, Spool } from './models';
	import { live } from './live.svelte';
	import { history } from './history.svelte';
	import { service } from './service.svelte';
	import { resolve } from '$app/paths';
	import { goto } from '$app/navigation';
	import { ISSUES_URL } from './project';
	import { plannedText } from './planned';
	import { ask } from './confirm.svelte';
	import { queueCall } from './queue-api';
	import { toast } from 'svelte-sonner';
	import { ago, badgeText, cameraSrc, doneAt, duration, layersText, paceText, timeLeft, faultText, filament, isActive, isPaused, isPrinting, isStale, lastPrint, fileEvents, fileEventTitle, nextEventText, shortEventText, offlineText, reasonText, singleSpool, slots, stateOf, tempView } from './view';
	import { cameraFeed } from './camera-feed.svelte';
	import { cardPrefs, type TimeView } from './card-prefs.svelte';

	// The picture carries the printer's name and the print; the controls sit right under it and keep
	// that place in every state, so messages and planned events come below them. The card lays itself
	// out from its own width: a wide one has the spools and temperatures beside the picture.
	let { p, spools }: { p: Printer; spools: Spool[] } = $props();

	const st = $derived(stateOf(p));
	const active = $derived(isActive(p));
	const cam = $derived(cameraSrc(p));
	// Dropped while the tab is hidden and reopened when the page is back (#318).
	cameraFeed.start();
	const camShown = $derived(cameraFeed.srcFor(cam));
	const canvas = $derived(slots(p));
	const single = $derived(canvas.length ? null : singleSpool(p, spools));
	// A spool's grams during a print are Spooler's estimate (#148): marked ≈, said in words below.
	const estimating = $derived(canvas.some((s) => s.estimated) || !!single?.estimated);
	const used = $derived(filament(p));
	const spoolman = $derived(live.enabled('spoolman'));
	const canPickSpool = $derived(spoolman && live.perms.includes('filament.manage'));
	const openPicker = (trayId: number | null) => {
		live.picker = { printerId: p.id, trayId };
	};
	const done = $derived(doneAt(p));
	// While idle, the newest finished print for this printer (history is newest first).
	const last = $derived(lastPrint(history.list, p.id));
	// A print planned to start later here (#313), and whether this user may call it off.
	const planned = $derived(plannedText(p));
	const canStart = $derived(live.perms.includes('print.start') || !live.user);
	const canLabel = $derived(live.perms.includes('maintenance') || !live.user);
	async function cancelPlan() {
		if (!(await ask({ title: 'Cancel the planned start?', description: `${p.planned?.filename.split('/').pop() ?? ''} · ${planned}`, action: 'Cancel start' }))) return;
		try {
			await queueCall('DELETE', `/api/planned/${encodeURIComponent(p.id)}`);
			toast('Planned start cancelled');
		} catch (e) {
			toast.error((e as Error).message);
		}
	}
	// How the print keeps to the slicer's plan, when the finish comes from the file (#158).
	const pace = $derived(done ? paceText(p) : null);
	const pct = $derived(Math.round(p.progress ?? 0));
	// The spools grow with the card, so a wide card's detail rail does not end in a large blank;
	// on a stacked (mobile-width) card the spool block raises the variable for larger reels.
	const reelSize = 'var(--reel-size, clamp(36px, 8cqi, 96px))';
	const pl = $derived(fileEvents(p));
	const reason = $derived(p.state_reason ? reasonText(p.state_reason) : null);
	const stale = $derived(isStale(p, live.serverNow()));
	const capturing = $derived(live.forensicsActive.some((s) => s.printer_id === null || s.printer_id === p.id));
	const pluginStatus = $derived(pluginUi.of('printer.card.status', p.id));
	// Status facts keep their names for screen readers and show them on wide cards; narrow cards use the compact icon row.
	const factLabel = 'sr-only @min-[340px]:not-sr-only';
	// The camera stream dropped: say so, with the CC2's known fix.
	let camFailed = $state(false);
	$effect(() => {
		// A new stream (another printer camera, or a reconnect) gets a fresh chance.
		if (camShown) camFailed = false;
	});
	const showsCamera = $derived(!!camShown && live.enabled('camera') && !camFailed);
	// Only a printer that reports its light (CC2) gets the "Light off" cover on the camera.
	const lightKnown = $derived(p.status?.LightStatus != null);
	// A detected failure also gets a danger pill on the picture; a single suspect check stays in the status line.
	const spaghettiAlert = $derived(isPrinting(p) && p.spaghetti?.state === 'alert');
	const SPAGHETTI: Record<string, { icon: typeof CircleCheck; tone: string; label: string }> = {
		ok: { icon: CircleCheck, tone: 'text-muted-foreground', label: 'Obico check OK' },
		suspect: { icon: TriangleAlert, tone: 'text-warning', label: 'Obico check: looks off' },
		alert: { icon: TriangleAlert, tone: 'text-danger', label: 'Obico check: failure detected' },
		unavailable: { icon: EyeOff, tone: 'text-muted-foreground', label: 'Obico detector unreachable' }
	};
	// A print on the card: a running one, or one that just ended and still names its file.
	const shown = $derived(active || (!!p.filename && ['complete', 'cancelled', 'error'].includes(p.state)));
	// The time in the corner of the picture cycles on click: finish time, elapsed, time left.
	// The choice is remembered across printer cards and reloads on this device.
	const left = $derived(timeLeft(p));
	const timeText = $derived(
		cardPrefs.timeView === 'eta'
			? done ?? '—'
			: cardPrefs.timeView === 'elapsed'
				? `${duration(p.time_elapsed)} elapsed`
				: active && left != null ? `${duration(left)} left` : '—'
	);
	const timeHint = $derived(
		cardPrefs.timeView === 'eta'
			? 'Showing finish time · click for elapsed'
			: cardPrefs.timeView === 'elapsed'
				? 'Showing elapsed · click for time left'
				: 'Showing time left · click for finish time'
	);
	const cycleTime = () => {
		const next: TimeView = cardPrefs.timeView === 'eta' ? 'elapsed' : cardPrefs.timeView === 'elapsed' ? 'left' : 'eta';
		cardPrefs.setTimeView(next);
	};
	// Every pill on the picture shares one shape and solid tone: a 15 % tint would let a bright picture through.
	const PILL_TONE: Record<string, string> = {
		info: 'bg-info text-background hover:bg-info/80',
		warning: 'bg-warning text-background hover:bg-warning/80',
		success: 'bg-success text-background hover:bg-success/80',
		danger: 'bg-danger text-background hover:bg-danger/80'
	};
	const pill = $derived(PILL_TONE[/text-(\w+)$/.exec(st.tone)?.[1] ?? ''] ?? 'bg-black/70 text-foreground hover:bg-black/80');
	const serviceDue = $derived(live.enabled('service_log') && service.duePrinters.has(p.id));
	const firmwareUntested = $derived(p.firmware_tested === false && !!p.firmware_version);
	const obicoAlert = $derived(isPrinting(p) && p.spaghetti?.state === 'alert');
	const alertCount = $derived(Number(obicoAlert) + Number(capturing) + Number(serviceDue) + Number(firmwareUntested));
	const alertLabels = $derived([
		obicoAlert ? 'Possible print failure' : '',
		capturing ? 'Capturing' : '',
		serviceDue ? 'Service due' : '',
		firmwareUntested ? `fw ${p.firmware_version} untested` : ''
	].filter(Boolean));
	const alertSummary = $derived(`${alertCount} ${alertCount === 1 ? 'alert' : 'alerts'}: ${alertLabels.join(', ')}`);
	const alertTone = $derived(obicoAlert ? PILL_TONE.danger : PILL_TONE.warning);
	const serviceHref = $derived(`${resolve('/service/printer')}?id=${encodeURIComponent(p.id)}`);
	const temps = $derived([
		{ label: 'Nozzle', now: p.nozzle_temp, target: p.nozzle_target, tone: 'text-primary-ink' },
		{ label: 'Bed', now: p.bed_temp, target: p.bed_target, tone: 'text-warning' },
		{ label: 'Chamber', now: p.chamber_temp, target: p.chamber_target, tone: 'text-info' }
	]);
	const FAN_DEFS = [
		{ key: 'fan_part', label: 'Part' },
		{ key: 'fan_aux', label: 'Aux' },
		{ key: 'fan_chamber', label: 'Chamber' }
	] as const;
	const fans = $derived(
		FAN_DEFS.filter((f) => (p.capabilities ?? []).includes(f.key) || p[f.key] != null)
			.map((f) => ({ label: f.label, now: p[f.key] ?? null }))
	);
	const heat = (t: (typeof temps)[number]) => {
		const v = tempView(t.now, t.target, active);
		const tone = !p.connected ? 'text-muted-foreground' : v.tone === 'own' ? t.tone : v.tone === 'hot' ? 'text-warning' : '';
		// A chamber without a heater of its own has nothing to be "off".
		return { tone, note: !p.connected || (t.label === 'Chamber' && !t.target) ? '' : v.note };
	};
	// The printer's error code panel on the Service page, opened at this code.
	const codeHref = (code: string | number) => `${resolve('/service/printer')}?id=${encodeURIComponent(p.id)}&code=${encodeURIComponent(String(code))}`;
</script>

{#snippet notices()}
	{#if reason && p.state_reason}
		<div class="mx-4 mb-3 rounded-sm border p-2.5 text-xs {p.state_reason.kind === 'error' ? 'border-danger/40 bg-danger/10' : 'border-warning/40 bg-warning/10'}">
			<div><strong>{reason.title}</strong> {reason.by}{reason.detail ? ` — ${reason.detail}` : ''}</div>
			{#if p.state_reason.action}<div class="text-muted-foreground mt-1">{p.state_reason.action}</div>{/if}
			{#if p.state_reason.code}
				{#if live.enabled('service_log')}
					<a class="text-muted-foreground hover:text-foreground mt-1 block underline-offset-2 hover:underline" title="What this code means" href={codeHref(p.state_reason.code)}>Code: {p.state_reason.code} ›</a>
				{:else}<div class="text-muted-foreground mt-1">Code: {p.state_reason.code}</div>{/if}
			{/if}
		</div>
	{:else if p.standalone_fault}
		<div class="mx-4 mb-3 rounded-sm border border-danger/40 bg-danger/10 p-2.5 text-xs">
			<div><strong>Fault</strong> reported by printer — {faultText(p.standalone_fault)}</div>
			{#if p.standalone_fault.action}<div class="text-muted-foreground mt-1">{p.standalone_fault.action}</div>{/if}
			{#if p.standalone_fault.code}
				{#if live.enabled('service_log')}
					<a class="text-muted-foreground hover:text-foreground mt-1 block underline-offset-2 hover:underline" title="What this code means" href={codeHref(p.standalone_fault.code)}>Code: {p.standalone_fault.code} ›</a>
				{:else}<div class="text-muted-foreground mt-1">Code: {p.standalone_fault.code}</div>{/if}
			{/if}
		</div>
	{/if}

	<!-- What is worth knowing now, one line each; a line shows only when it applies. -->
	<ul class="lines space-y-1.5 border-t px-4 py-2 text-xs">
		{#if stale && p.last_seen}
			<li class="text-warning"><TriangleAlert />Last updated {ago(live.serverNow() - p.last_seen)}</li>
		{/if}
		{#if shown}
			<li class="facts text-muted-foreground">
				<div class="fact" title="Layer {layersText(p)}">
					<Layers class="size-4" />
					<span class={factLabel}>{'Layer '}</span><span class="tabular-nums">{layersText(p)}</span>
				</div>
				{#if used}
					<div class="fact" title="Filament used">
						<SpoolIcon class="size-4" />
						<span class={factLabel}>{'Filament '}</span><span class="tabular-nums">{used}</span>
					</div>
				{/if}
				{#if pace}
					<div class="fact" title="Measured against the slicer's own time plan for this file">
						<Gauge class="size-4" />
						<span class={factLabel}>{'Pace '}</span><span>{pace}</span>
					</div>
				{/if}
				{#if active && pl.next}
					<div class="fact" title={nextEventText(pl.next)}>
						{#if pl.next.kind === 'pause'}<CirclePause class="size-4" />{:else}<span class="swatch size-3.5 shrink-0" style:--swatch={pl.next.color || null} aria-hidden="true"></span>{/if}
						<span class={factLabel}>{'Next: '}</span>
						<span class="sr-only">{nextEventText(pl.next)}</span>
						<span class="tabular-nums" aria-hidden="true">{shortEventText(pl.next)}</span>
					</div>
				{/if}
				{#if isPaused(p)}
					<div class="fact">finish time updates when the print resumes</div>
				{/if}
			</li>
		{:else if last}
			<li class="facts text-muted-foreground">
				<div class="fact fact-file" title="Last: {last.filename}">
					<CalendarClock class="size-4" />
					<span class={factLabel}>{'Last print: '}</span>
					<span class="file-name">{last.filename}</span>
				</div>
				{#if last.result || last.when || last.elapsed}
					<div class="fact">
						<Clock class="size-4" />
						<span>{[last.result, last.when, last.elapsed].filter(Boolean).join(', ')}</span>
					</div>
				{/if}
				{#if last.layers}
					<div class="fact" title="Layer {last.layers}">
						<Layers class="size-4" /><span class={factLabel}>{'Layer '}</span><span class="tabular-nums">{last.layers}</span>
					</div>
				{/if}
				{#if last.filament}
					<div class="fact" title="Filament used">
						<SpoolIcon class="size-4" /><span class={factLabel}>{'Filament '}</span><span class="tabular-nums">{last.filament}</span>
					</div>
				{/if}
			</li>
		{/if}
		{#if planned}
			<li>
				<CalendarClock class="text-info" />
				<span class="min-w-0 flex-1"><span class="font-medium">{planned}</span><span class="text-muted-foreground block truncate">{p.planned?.filename.split('/').pop()}</span></span>
				{#if canStart}<Button size="xs" variant="secondary" aria-label="Cancel the planned start" onclick={cancelPlan}>Cancel</Button>{/if}
			</li>
		{/if}
		{#if p.filament_notice}<li class="text-warning"><TriangleAlert />{p.filament_notice}</li>{/if}
		{#if isPrinting(p) && p.spaghetti}
			{@const sp = SPAGHETTI[p.spaghetti.state] ?? SPAGHETTI.unavailable}
			{@const checked = new Date(p.spaghetti.at * 1000)}
			<li class={sp.tone} title="Last check {checked.toLocaleTimeString()}">
				<sp.icon aria-hidden="true" />
				<span class="min-w-0 flex-1">{sp.label}{p.spaghetti.state === 'suspect' && p.spaghetti.frames ? ` (${p.spaghetti.bad} of ${p.spaghetti.frames} checks)` : ''}</span>
				<span class="text-muted-foreground tabular-nums">{checked.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}</span>
			</li>
		{/if}
		{#if isPrinting(p) && p.dataset}
			<li class="flex-wrap" title="Pictures saved for the failure-detection data">
				<span class="text-muted-foreground flex-1">Collecting pictures ({p.dataset.pictures})</span>
				{#if canLabel}
					<Button size="xs" variant="secondary" onclick={() => live.markPicture(p.id, 'ok')}>Looks OK</Button>
					<Button size="xs" variant="secondary" onclick={() => live.markPicture(p.id, 'failed')}>Failing now</Button>
				{/if}
			</li>
		{/if}
	</ul>

	{#if pluginStatus.length}
		<div class="space-y-1.5 border-t px-4 py-2">
			{#each pluginStatus as item (item.plugin_id)}
				<PluginItem {item} />
			{/each}
		</div>
	{/if}
{/snippet}

<Card.Root size="sm" class="gap-0 py-0 [container-type:inline-size]">
	<div class="card-body">
		<div class="camera-col">
			<!-- Narrow cards keep the camera clear: title, status and grouped alerts sit in a normal header above it. -->
			<div class="mobile-head">
				<div class="mobile-title">
					{#if shown}
						<Card.Title class="mobile-filename truncate text-sm! font-semibold" title={p.filename}>{p.filename || 'Print'}</Card.Title>
						<div class="mobile-name text-muted-foreground truncate text-xs" title={p.name}>{p.name}</div>
					{:else}
						<Card.Title class="mobile-filename truncate text-sm! font-semibold" title={p.name}>{p.name}</Card.Title>
					{/if}
				</div>
				<div class="mobile-head-actions">
					<Badge variant="ghost" class="min-w-0 shrink {st.tone}"><span class="min-w-0 truncate">{badgeText(p)}</span></Badge>
					{#if alertCount > 0}
						<DropdownMenu.Root>
							<DropdownMenu.Trigger>
								{#snippet child({ props })}
									<Button {...props} size="sm" variant="ghost" class="h-7 gap-1 rounded-full px-2 text-xs font-semibold {alertTone}" aria-label={alertSummary} title={alertSummary}>
										<TriangleAlert class="size-3.5" aria-hidden="true" />{alertCount}
									</Button>
								{/snippet}
							</DropdownMenu.Trigger>
							<DropdownMenu.Content align="end" class="w-64">
								{#if obicoAlert}
									{#if live.perms.includes('settings.manage')}
										<DropdownMenu.Item onSelect={() => goto(resolve('/settings/camera'))}>
											<TriangleAlert class="text-danger size-4" aria-hidden="true" />
											<span class="flex min-w-0 flex-col"><span>Possible print failure</span><span class="text-muted-foreground text-2xs">Obico thinks this print may have failed</span></span>
										</DropdownMenu.Item>
									{:else}
										<div class="flex items-start gap-2 rounded-sm px-2 py-1.5 text-sm">
											<TriangleAlert class="text-danger size-4 shrink-0" aria-hidden="true" />
											<span class="flex min-w-0 flex-col"><span>Possible print failure</span><span class="text-muted-foreground text-2xs">Obico thinks this print may have failed</span></span>
										</div>
									{/if}
								{/if}
								{#if capturing}
									<DropdownMenu.Item onSelect={() => goto(resolve('/settings/forensics'))}>
										<Bug class="text-warning size-4" aria-hidden="true" />
										<span class="flex min-w-0 flex-col"><span>Capturing</span><span class="text-muted-foreground text-2xs">Forensics capture is recording</span></span>
									</DropdownMenu.Item>
								{/if}
								{#if serviceDue}
									<DropdownMenu.Item onSelect={() => goto(serviceHref)}>
										<Wrench class="text-warning size-4" aria-hidden="true" />
										<span class="flex min-w-0 flex-col"><span>Service due</span><span class="text-muted-foreground text-2xs">Open this printer's service book</span></span>
									</DropdownMenu.Item>
								{/if}
								{#if firmwareUntested}
									<DropdownMenu.Item onSelect={() => window.open(ISSUES_URL, '_blank', 'noopener')}>
										<TriangleAlert class="text-warning size-4" aria-hidden="true" />
										<span class="flex min-w-0 flex-col"><span>Firmware untested</span><span class="text-muted-foreground text-2xs">fw {p.firmware_version} · report on GitHub</span></span>
									</DropdownMenu.Item>
								{/if}
							</DropdownMenu.Content>
						</DropdownMenu.Root>
					{/if}
				</div>
			</div>
			<!-- The dark theme's tokens in both modes: this text lies on a picture, not on the page. -->
			<div class="picture dark text-foreground relative isolate flex flex-col overflow-hidden bg-black" class:has-camera={showsCamera}>
				{#if showsCamera}
					<img src={camShown} alt="Camera of {p.name}" class="absolute inset-0 -z-10 size-full scale-[1.01] object-cover" onerror={() => (camFailed = true)} />
				{/if}
				<div class="picture-head flex flex-wrap items-start gap-x-2 gap-y-1.5 bg-linear-to-b from-black/80 via-black/65 to-transparent px-4 pt-2.5 pb-6">
					<div class="camera-title flex min-w-0 flex-1 basis-48 flex-col gap-0.5">
						{#if shown}
							<Card.Title class="line-clamp-2 text-base! font-semibold break-words @max-[559px]:text-sm!" title={p.filename}>{p.filename || 'Print'}</Card.Title>
							<div class="text-foreground/75 line-clamp-1 text-xs break-words" title={p.name}>{p.name}</div>
						{:else}
							<Card.Title class="line-clamp-2 text-base! font-semibold break-words @max-[559px]:text-sm!" title={p.name}>{p.name}</Card.Title>
						{/if}
					</div>
					<div class="mt-1 ml-auto flex max-w-full flex-wrap items-center justify-end gap-1.5 text-xs">
						<Badge variant="ghost" class={pill}>{badgeText(p)}</Badge>
						{#if spaghettiAlert}
							<Badge variant="ghost" class={PILL_TONE.danger} role="status" title="Obico thinks this print may have failed. Check the camera."><TriangleAlert />Possible print failure</Badge>
						{/if}
						{#if capturing}
							<Badge href={resolve('/settings/forensics')} variant="ghost" class={PILL_TONE.warning} title="A forensics capture is recording this printer. Stop it in Settings → Forensics &amp; diagnostics."><Bug />Capturing</Badge>
						{/if}
						{#if live.enabled('service_log') && service.duePrinters.has(p.id)}
							<Badge href={serviceHref} variant="ghost" class={PILL_TONE.warning} title="A service reminder is due. Open this printer's service book."><Wrench />Service due</Badge>
						{/if}
						{#if p.firmware_tested === false && p.firmware_version}
							<Badge href={ISSUES_URL} target="_blank" rel="noopener" variant="ghost" class={PILL_TONE.warning}
								aria-label="Firmware {p.firmware_version} has not been tested with this version of Spooler. Report it on GitHub."
								title="Firmware {p.firmware_version} has not been tested with this version of Spooler. If something doesn't work as expected, it may be the firmware. Please report it on GitHub.">
								<TriangleAlert /><span class="hidden sm:inline">fw {p.firmware_version} untested</span><span class="sm:hidden">Untested</span>
							</Badge>
						{/if}
					</div>
				</div>

				<div class="grid flex-1 place-items-center px-4 text-center">
					{#if !showsCamera}
						<div class="text-muted-foreground flex flex-col items-center gap-1.5 text-sm">
							<VideoOff class="size-5" />
							{#if !p.connected}{offlineText(p)}
							{:else if p.camera_connected === false}Camera not connected on printer
							{:else if camFailed}No camera feed. If it stays dark, the printer's camera service may have stopped: power cycle the printer.
							{:else}No camera feed{/if}
						</div>
					{:else if lightKnown && !live.lightOn(p)}
						<button class="flex items-center gap-2 rounded-sm bg-black/65 px-3 py-2 text-sm hover:bg-black/80" onclick={() => live.action(p.id, 'light_on')}>
							<Lightbulb class="size-4" />Light off · turn it on
						</button>
					{/if}
				</div>

				{#if shown}
					<div class="camera-readout flex items-center justify-between gap-3 px-4 pt-6 pb-1.5 text-base tabular-nums @max-[559px]:text-sm">
						<span class="font-bold">{pct}%</span>
						{#if active}
							<button
								type="button"
								class="hover:text-foreground focus-visible:ring-foreground/50 text-foreground/90 rounded-sm font-medium focus-visible:ring-2 focus-visible:outline-none"
								title={timeHint}
								aria-label="Print time display: {timeHint}"
								onclick={cycleTime}
							>{timeText}</button>
						{:else}
							<span class="text-foreground/85 font-medium">{duration(p.time_elapsed)} elapsed</span>
						{/if}
					</div>
					<!-- Full width on the picture's last edge, so it reads as the border to the controls. -->
					<div class="relative shrink-0">
						<Progress value={pct} class="h-1 rounded-none" aria-label="Print progress" />
						{#each pl.ticks as t, i (i)}
							{#if t.kind === 'pause'}
								<span class="tick left-(--at) bg-warning" style:--at="{t.at}%" title="Pause at layer {t.layer}"></span>
							{:else}
								<!-- A filament change, in the colour it changes to (#396). -->
								<span class="tick tick-colour left-(--at)" style:--at="{t.at}%" style:--swatch={t.color || null} title={fileEventTitle(t)}></span>
							{/if}
						{/each}
					</div>
				{/if}
			</div>

			<Controls {p}>{@render notices()}</Controls>
		</div>

		<div class="detail-col">
			{#if canvas.length || single || spoolman}
				<Card.Content class="spool-block gap-0 px-5 py-2.5">
					<div class="text-muted-foreground mb-2 text-xs font-semibold tracking-wider uppercase">
						{canvas.length ? `Canvas · ${canvas.length} slots` : 'Spool'}
					</div>
					{#if canvas.length}
						<div class="slot-grid" class:two={canvas.length === 2}>
							{#each canvas as s (s.n)}
								<button
									class="flex min-w-0 flex-col items-center justify-center gap-1 rounded-sm border p-1.5 text-center transition-colors disabled:pointer-events-none {s.ask || (s.unlinked && spoolman) ? 'border-warning/40 bg-warning/15 hover:bg-warning/20' : 'border-transparent hover:bg-muted/70'} {s.empty ? 'opacity-50' : ''}"
									disabled={!canPickSpool}
									aria-current={s.active ? 'true' : undefined}
									title={!canPickSpool ? undefined : s.active ? `Active slot ${s.n}${s.ask ? ' — choose which spool it is' : s.unlinked && spoolman ? ' — no spool is linked, so its filament is not tracked' : ''}` : s.ask ? `Which spool is in slot ${s.n}? Pick it` : s.unlinked && spoolman ? `Slot ${s.n} is loaded, but no spool is linked: its filament isn't tracked` : `Link a spool to slot ${s.n}`}
									onclick={() => openPicker(s.n - 1)}
								>
									<Reel pct={s.empty ? 0 : s.grams != null ? s.pct : null} color={s.color} label={String(s.n)} size={reelSize} active={s.active} />
									{#if s.active}<span class="sr-only">Active slot. </span>{/if}
									<div class="w-full text-2xs font-semibold break-words">{s.material || '—'}{#if s.grams != null}{' '}{#if s.estimated}<span aria-hidden="true">≈</span><span class="sr-only">about </span>{/if}{s.grams}g{/if}</div>
									<div class="w-full text-3xs break-words {s.ask || (s.unlinked && spoolman) ? 'text-warning font-semibold leading-tight' : 'text-muted-foreground'}">{s.name}</div>
								</button>
							{/each}
						</div>
					{:else if single}
						<button class="hover:bg-muted/70 flex w-full items-center gap-2.5 rounded-sm p-2 text-left transition-colors disabled:pointer-events-none" disabled={!canPickSpool} title={canPickSpool ? 'Change the spool' : undefined} onclick={() => openPicker(null)}>
							<Reel pct={single.pct} color={single.color} label="1" size={reelSize} />
							<div class="min-w-0 text-xs leading-tight">
								<div class="font-semibold break-words">
									{single.material} · <span class="whitespace-nowrap">{#if single.estimated}<span aria-hidden="true">≈ </span><span class="sr-only">about </span>{/if}{single.grams} g / {single.total} g</span>
									{#if single.none}<Badge variant="secondary" class="ml-1 h-4 bg-danger/20 px-1.5 text-3xs text-danger">Empty</Badge>
									{:else if single.low}<Badge variant="secondary" class="ml-1 h-4 bg-warning/20 px-1.5 text-3xs text-warning">Low</Badge>{/if}
								</div>
								<div class="text-muted-foreground break-words">{single.name}</div>
							</div>
						</button>
					{:else}
						<button class="text-muted-foreground hover:bg-accent hover:text-foreground flex w-full items-center justify-center rounded-sm border border-dashed p-3 text-sm disabled:pointer-events-none" disabled={!canPickSpool} onclick={() => openPicker(null)}>
							No spool assigned{canPickSpool ? ' · Assign' : ''}
						</button>
					{/if}
					{#if estimating}
						<p class="text-muted-foreground mt-1.5 text-3xs">≈ Estimated while it prints. The real weight follows when the print ends.</p>
					{/if}
				</Card.Content>
			{/if}

			<div class="temps-block px-5 py-2.5">
				<div class="text-muted-foreground mb-2 text-xs font-semibold tracking-wider uppercase">Temperatures</div>
				<div class="temps-row flex items-start justify-between gap-2">
					{#each temps as t, i (t.label)}
						{@const h = heat(t)}
						<div class="min-w-0 {i === temps.length - 1 ? 'text-right' : ''}">
							<div class="text-muted-foreground text-3xs font-medium tracking-wide uppercase">{t.label}</div>
							<div class="text-lg leading-tight font-semibold tabular-nums {h.tone}">{p.connected && t.now != null ? `${Math.round(t.now)}°` : '—'}</div>
							<div class="text-muted-foreground text-2xs">{h.note}</div>
						</div>
					{/each}
				</div>
			</div>

			{#if fans.length}
				<div class="fans-block px-5 py-2.5">
					<div class="text-muted-foreground mb-2 text-xs font-semibold tracking-wider uppercase">Fans</div>
					<div class="flex items-start justify-between gap-2">
						{#each fans as f, i (f.label)}
							<div class="min-w-0 {i === fans.length - 1 ? 'text-right' : ''}">
								<div class="text-muted-foreground text-3xs font-medium tracking-wide uppercase">{f.label}</div>
								<div class="text-foreground text-sm leading-tight font-medium tabular-nums">{p.connected && f.now != null ? `${Math.round(f.now)}%` : '—'}</div>
							</div>
						{/each}
					</div>
				</div>
			{/if}
		</div>
	</div>
</Card.Root>

<style>
	/* The card's own width decides the shape, not the screen: a wide card puts the camera beside
	   the spools and temperatures, a narrow one stacks them below the controls. */
	.card-body {
		display: block;
	}

	.camera-col,
	.detail-col {
		min-width: 0;
	}

	.detail-col,
	.detail-col > .temps-block {
		border-top: 1px solid var(--border);
	}

	.mobile-head {
		display: none;
	}

	.mobile-title {
		min-width: 6.5rem;
		flex: 1;
	}

	.mobile-head-actions {
		display: flex;
		min-width: 0;
		flex: 0 1 auto;
		align-items: center;
		gap: 6px;
	}

	@container (max-width: 559px) {
		.mobile-head {
			display: flex;
			align-items: center;
			gap: 8px;
			height: 56px;
			padding: 7px 12px;
			overflow: hidden;
			border-bottom: 1px solid var(--border);
		}

		.picture-head {
			display: none;
		}
	}

	/* Tall enough for a two-line file name in every state, so the controls below never move. */
	.picture {
		width: 100%;
		max-width: 100%;
		min-height: 14.5rem;
	}

	.picture.has-camera {
		aspect-ratio: 4 / 3;
	}

	.picture .camera-title,
	.picture .camera-readout {
		text-shadow: 0 1px 2px color-mix(in oklch, var(--background) 70%, transparent);
	}

	/* A planned event on the progress bar: taller than the bar, with a dark edge on any colour. */
	.tick {
		position: absolute;
		top: -6px;
		width: 4px;
		height: 10px;
		translate: -50% 0;
		border-radius: 2px;
		box-shadow: 0 0 0 1.5px var(--background);
	}

	.tick-colour {
		background: var(--swatch, var(--muted-foreground));
	}

	.lines {
		container-type: inline-size;
	}

	.lines > :global(li) {
		display: flex;
		align-items: center;
		gap: 0.5rem;
	}

	.lines > :global(li > *) {
		flex-shrink: 0;
	}

	.lines > :global(li > span:not([aria-hidden])) {
		flex-shrink: 1;
		min-width: 0;
		overflow-wrap: anywhere;
	}

	.lines > :global(li > svg) {
		width: 1rem;
		height: 1rem;
	}

	/* Facts are whole segments: when the row runs out of room, each icon + value pair
	   moves to the next line together rather than breaking between its parts. */
	.lines > :global(li.facts) {
		flex-wrap: wrap;
		gap: 0.25rem 0.75rem;
	}

	.fact {
		display: inline-flex;
		align-items: center;
		gap: 0.25rem;
		white-space: nowrap;
	}

	.lines > :global(li > .fact-file) {
		flex-shrink: 1;
		min-width: 0;
	}

	.fact-file > :global(svg) {
		flex-shrink: 0;
	}

	.fact-file .file-name {
		overflow: hidden;
		min-width: 0;
		text-overflow: ellipsis;
		white-space: nowrap;
	}

	:global(.spool-block) {
		--reel-size: clamp(36px, 8cqi, 96px);
	}

	@container (max-width: 559px) {
		:global(.spool-block) {
			--reel-size: clamp(60px, 18cqi, 96px);
		}
	}

	.lines:not(:has(> :global(li))) {
		display: none;
	}

	/* Wide card: picture + controls on the left, spools and temperatures on the right. */
	@container (min-width: 560px) {
		.card-body {
			display: grid;
			grid-template-columns: minmax(0, 1fr) min(var(--rail-width, clamp(295px, 36%, 330px)), 42%);
		}

		.detail-col {
			border-top: 0;
			border-left: 1px solid var(--border);
		}

		.picture,
		.picture.has-camera {
			aspect-ratio: 16 / 10;
		}

		/* The rail is a column of its own: the temperatures sit at the card's
		   foot, so a tall spool block or a missing one does not leave a blank tail. */
		.detail-col {
			display: flex;
			flex-direction: column;
		}

		/* No rule over the temperatures here: the rail's own edge and the shared
		   section heading separate them without a divider at an unrelated height. */
		.detail-col > .temps-block {
			margin-top: auto;
			border-top: 0;
		}
	}

	/* The CC2's physical spool order: 1 top-left, 2 bottom-left, 3 bottom-right, 4 top-right.
	   Two slots use the top row; three leave the top-right empty. */
	.slot-grid {
		display: grid;
		grid-template-columns: repeat(2, minmax(0, 1fr));
		gap: 4px;
	}

	.slot-grid > :nth-child(1) {
		grid-area: 1 / 1;
	}

	.slot-grid > :nth-child(2) {
		grid-area: 2 / 1;
	}

	.slot-grid > :nth-child(3) {
		grid-area: 2 / 2;
	}

	.slot-grid > :nth-child(4) {
		grid-area: 1 / 2;
	}

	.slot-grid.two > :nth-child(2) {
		grid-area: 1 / 2;
	}

</style>
