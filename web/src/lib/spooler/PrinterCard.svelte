<script lang="ts">
	import * as Card from '#lib/components/ui/card/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Progress } from '#lib/components/ui/progress/index.js';
	import Reel from './Reel.svelte';
	import Controls from './Controls.svelte';
	import PluginItem from './PluginItem.svelte';
	import { pluginUi } from './plugin-ui.svelte';
	import { Layers, Spool as SpoolIcon, Timer, VideoOff, FolderOpen, TriangleAlert, Wrench, Lightbulb, CalendarClock, Bug } from '@lucide/svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import type { Printer, Spool } from './models';
	import { live } from './live.svelte';
	import { history } from './history.svelte';
	import { service } from './service.svelte';
	import { resolve } from '$app/paths';
	import { ISSUES_URL } from './project';
	import { plannedText } from './planned';
	import { ask } from './confirm.svelte';
	import { queueCall } from './queue-api';
	import { toast } from 'svelte-sonner';
	import { ago, badgeText, cameraSrc, doneAt, duration, layersText, paceText, timeLeft, faultText, filament, fullName, isActive, isPaused, isPrinting, isStale, lastPrint, fileEvents, nextEventText, offlineText, reasonText, shortName, singleSpool, slots, stateOf, tempView } from './view';
	import { cameraFeed } from './camera-feed.svelte';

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
	const openPicker = (trayId: number | null) => {
		live.picker = { printerId: p.id, trayId };
	};
	const done = $derived(doneAt(p));
	// While idle, the newest finished print for this printer (history is newest first).
	const last = $derived(lastPrint(history.list, p.id));
	// A print planned to start later here (#313), and whether this user may call it off.
	const planned = $derived(plannedText(p));
	const canStart = $derived(live.perms.includes('print.start') || !live.user);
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
	// The spools grow with the card, so a wide card's detail rail does not end in a large blank.
	const reelSize = 'clamp(36px, 8cqi, 96px)';
	const pl = $derived(fileEvents(p));
	const reason = $derived(p.state_reason ? reasonText(p.state_reason) : null);
	const stale = $derived(isStale(p, live.serverNow()));
	const capturing = $derived(live.forensicsActive.some((s) => s.printer_id === null || s.printer_id === p.id));
	const pluginStatus = $derived(pluginUi.of('printer.card.status', p.id));
	// The camera stream dropped: say so, with the CC2's known fix.
	let camFailed = $state(false);
	$effect(() => {
		// A new stream (another printer camera, or a reconnect) gets a fresh chance.
		if (camShown) camFailed = false;
	});
	const showsCamera = $derived(!!camShown && live.enabled('camera') && !camFailed);
	// Only a printer that reports its light (CC2) gets the "Light off" cover on the camera.
	const lightKnown = $derived(p.status?.LightStatus != null);
	const SPAGHETTI: Record<string, [string, string]> = {
		ok: ['bg-success', 'Obico: everything looks OK'],
		suspect: ['bg-warning', 'Obico: something looks off'],
		alert: ['bg-danger', 'Obico: possible print failure'],
		unavailable: ['bg-muted-foreground', 'Obico: detector not reachable']
	};
	// A print on the card: a running one, or one that just ended and still names its file.
	const shown = $derived(active || (!!p.filename && ['complete', 'cancelled', 'error'].includes(p.state)));
	const printLine = $derived(
		[`Layer ${layersText(p)}`, active && timeLeft(p) != null ? `${duration(timeLeft(p))} left` : null, done ? done.replace(/^Done /, 'done ') : null].filter(Boolean).join(' · ')
	);
	const lastLine = $derived(last ? [last.result, last.when, last.elapsed].filter(Boolean).join(' · ') : '');
	// The state on the picture is a solid pill: a 15 % tint would let a bright picture through.
	const SOLID: Record<string, string> = { info: 'bg-info text-background', warning: 'bg-warning text-background', success: 'bg-success text-background', danger: 'bg-danger text-background' };
	const pill = $derived(SOLID[/text-(\w+)$/.exec(st.tone)?.[1] ?? ''] ?? 'bg-black/70 text-foreground');
	const temps = $derived([
		{ label: 'Nozzle', now: p.nozzle_temp, target: p.nozzle_target, tone: 'text-primary-ink' },
		{ label: 'Bed', now: p.bed_temp, target: p.bed_target, tone: 'text-warning' },
		{ label: 'Chamber', now: p.chamber_temp, target: p.chamber_target, tone: 'text-info' }
	]);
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
	<ul class="lines space-y-1.5 border-t px-4 py-2.5 text-xs">
		{#if stale && p.last_seen}
			<li class="text-warning"><TriangleAlert />Last updated {ago(live.serverNow() - p.last_seen)}</li>
		{/if}
		{#if shown}
			<li class="text-muted-foreground">
				<Timer />
				<span class="tabular-nums">{duration(p.time_elapsed)} elapsed{#if used}{' '}· {used}{/if}{#if pace}{' '}· <span title="Measured against the slicer's own time plan for this file">{pace}</span>{/if}{#if isPaused(p)}{' '}· finish time updates when the print resumes{/if}</span>
			</li>
		{:else if last && (last.layers || last.filament)}
			<li class="text-muted-foreground">
				{#if last.layers}<Layers /><span class="tabular-nums">{last.layers}</span>{/if}
				{#if last.filament}<SpoolIcon class={last.layers ? 'ml-2' : ''} /><span class="tabular-nums">{last.filament}</span>{/if}
			</li>
		{/if}
		{#each active ? pl.upcoming : [] as e (`${e.kind}-${e.layer}`)}
			<li>
				{#if e.kind === 'pause'}<span class="mx-1.5 h-3.5 w-1 rounded-full bg-warning" aria-hidden="true"></span>
				{:else}<span class="swatch mx-0.5 size-3" style:--swatch={e.color || null} aria-hidden="true"></span>{/if}
				<span class="tabular-nums">{nextEventText(e)}</span>
			</li>
		{/each}
		{#if planned}
			<li>
				<CalendarClock class="text-info" />
				<span class="min-w-0 flex-1"><span class="font-medium">{planned}</span><span class="text-muted-foreground block truncate">{p.planned?.filename.split('/').pop()}</span></span>
				{#if canStart}<Button size="xs" variant="secondary" aria-label="Cancel the planned start" onclick={cancelPlan}>Cancel</Button>{/if}
			</li>
		{/if}
		{#if p.filament_notice}<li class="text-warning"><TriangleAlert />{p.filament_notice}</li>{/if}
		{#if isPrinting(p) && p.spaghetti}
			{@const sp = SPAGHETTI[p.spaghetti.state] ?? ['bg-muted-foreground', 'Obico']}
			<li title="Last check {new Date(p.spaghetti.at * 1000).toLocaleTimeString()}">
				<span class="mx-1 size-2 rounded-full {sp[0]}" aria-hidden="true"></span>
				<span class="min-w-0 flex-1">{sp[1]}{p.spaghetti.state === 'suspect' && p.spaghetti.frames ? ` (${p.spaghetti.bad} of ${p.spaghetti.frames} checks)` : ''}</span>
				<span class="text-muted-foreground tabular-nums">{new Date(p.spaghetti.at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}</span>
			</li>
		{/if}
		{#if isPrinting(p) && p.dataset}
			<li class="flex-wrap" title="Pictures saved for the failure-detection data">
				<span class="text-muted-foreground flex-1">Collecting pictures ({p.dataset.pictures})</span>
				<Button size="xs" variant="secondary" onclick={() => live.markPicture(p.id, 'ok')}>Looks OK</Button>
				<Button size="xs" variant="secondary" onclick={() => live.markPicture(p.id, 'failed')}>Failing now</Button>
			</li>
		{/if}
		{#if capturing}
			<li><Badge variant="secondary" class="gap-1 bg-danger/15 text-danger" role="status" title="A forensics capture is recording this printer. Stop it in Settings → Forensics."><Bug class="size-3" />Capturing</Badge></li>
		{/if}
		{#if live.enabled('service_log') && service.duePrinters.has(p.id)}
			<li><a href="{resolve('/service/printer')}?id={encodeURIComponent(p.id)}" class="inline-flex h-5 items-center gap-1 rounded-4xl bg-warning/15 px-2 font-medium whitespace-nowrap text-warning hover:bg-warning/25" title="A service reminder is due. Open this printer's service book."><Wrench class="size-3" />Service due</a></li>
		{/if}
		{#if p.firmware_tested === false && p.firmware_version}
			<li>
				<a href={ISSUES_URL} target="_blank" rel="noopener"
					class="inline-flex h-5 items-center gap-1 rounded-4xl bg-warning/15 px-2 font-medium whitespace-nowrap text-warning hover:bg-warning/25"
					aria-label="Firmware {p.firmware_version} has not been tested with this version of Spooler. Report it on GitHub."
					title="Firmware {p.firmware_version} has not been tested with this version of Spooler. If something doesn't work as expected, it may be the firmware. Please report it on GitHub.">
					<TriangleAlert class="size-3" /><span class="hidden sm:inline">fw {p.firmware_version} untested</span><span class="sm:hidden">Untested</span>
				</a>
			</li>
		{/if}
	</ul>

	{#if pluginStatus.length}
		<div class="space-y-1.5 border-t px-4 py-2.5">
			{#each pluginStatus as item (item.plugin_id)}
				<PluginItem {item} />
			{/each}
		</div>
	{/if}
{/snippet}

<Card.Root size="sm" class="gap-0 py-0 [container-type:inline-size]">
	<div class="card-body">
		<div class="camera-col">
			<!-- The dark theme's tokens in both modes: this text lies on a picture, not on the page. -->
			<div class="picture dark text-foreground relative isolate flex flex-col overflow-hidden bg-black" class:has-camera={showsCamera}>
				{#if showsCamera}
					<img src={camShown} alt="Camera of {p.name}" class="absolute inset-0 -z-10 size-full scale-[1.01] object-cover" onerror={() => (camFailed = true)} />
				{/if}
				<div class="flex items-center gap-2 bg-linear-to-b from-black/80 via-black/65 to-transparent px-4 pt-2.5 pb-6">
					<div class="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-2">
						<Card.Title class="line-clamp-2 text-base! font-semibold break-words" title={p.name}>{p.name}</Card.Title>
						<span class="text-foreground/85 text-xs break-words">
							<span class="model-full">{fullName(p)}</span>
							<span class="model-short">{shortName(p)}</span>
						</span>
					</div>
					<Badge class={pill}>{badgeText(p)}</Badge>
					<Button variant="ghost" size="icon" class="-mr-2 size-9 shrink-0 rounded-sm" disabled={!p.connected} title="Files" aria-label="Files" onclick={() => live.openFiles(p.id)}><FolderOpen class="size-4" /></Button>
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

				<div class="bg-linear-to-t from-black/85 via-black/75 to-transparent px-4 pt-8 pb-3">
					{#if shown}
						<div class="flex items-end gap-3">
							<span class="line-clamp-2 min-w-0 flex-1 text-sm font-medium break-words" title={p.filename}>{p.filename || 'Print'}</span>
							<span class="text-3xl leading-none font-semibold tabular-nums">{pct}%</span>
						</div>
						<div class="text-foreground/90 mt-0.5 mb-2 text-xs tabular-nums">{printLine}</div>
						<div class="relative">
							<Progress value={pct} class="h-1.5 bg-white/30" aria-label="Print progress" />
							{#each pl.ticks as t, i (i)}
								{#if t.kind === 'pause'}
									<span class="tick left-(--at) bg-warning" style:--at="{t.at}%" title="Pause at layer {t.layer}"></span>
								{:else}
									<!-- A filament change, in the colour it changes to (#396). -->
									<span class="tick tick-colour left-(--at)" style:--at="{t.at}%" style:--swatch={t.color || null} title="Filament change{t.material ? ` to ${t.material}` : ''} at layer {t.layer}"></span>
								{/if}
							{/each}
						</div>
					{:else if last}
						<div class="line-clamp-2 text-sm break-words" title={last.filename}>Last: {last.filename}</div>
						<div class="text-foreground/90 text-xs tabular-nums">{lastLine}</div>
					{:else}
						<div class="text-sm">No active print</div>
					{/if}
				</div>
			</div>

			<Controls {p}>{@render notices()}</Controls>
		</div>

		<div class="detail-col">
			{#if canvas.length || single || spoolman}
				<Card.Content class="py-3">
					<div class="text-muted-foreground mb-1.5 text-3xs font-medium uppercase tracking-wider">
						{canvas.length ? `Canvas · ${canvas.length} slots` : 'Spool'}
					</div>
					{#if canvas.length}
						<div class="slot-grid" class:two={canvas.length === 2}>
							{#each canvas as s (s.n)}
								<button
									class="hover:bg-muted/70 flex min-w-0 flex-col items-center justify-center gap-1 rounded-sm border p-1.5 text-center disabled:pointer-events-none {s.active ? 'border-primary' : s.ask || (s.unlinked && spoolman) ? 'border-warning/40' : 'border-transparent'} {s.ask || (s.unlinked && spoolman) ? 'bg-warning/15' : ''} {s.empty ? 'opacity-50' : ''}"
									disabled={!spoolman}
									title={s.ask ? `Which spool is in slot ${s.n}? Pick it` : s.unlinked && spoolman ? `Slot ${s.n} is loaded, but no spool is linked: its filament isn't tracked` : `Link a spool to slot ${s.n}`}
									onclick={() => openPicker(s.n - 1)}
								>
									<Reel pct={s.empty ? 0 : s.grams != null ? s.pct : null} color={s.color} label={String(s.n)} size={reelSize} />
									<div class="w-full text-2xs font-semibold break-words">{s.material || '—'}{#if s.grams != null}{' '}{#if s.estimated}<span aria-hidden="true">≈</span><span class="sr-only">about </span>{/if}{s.grams}g{/if}</div>
									<div class="w-full text-3xs break-words {s.ask || (s.unlinked && spoolman) ? 'text-warning font-semibold leading-tight' : 'text-muted-foreground'}">{s.name}</div>
								</button>
							{/each}
						</div>
					{:else if single}
						<button class="border-primary hover:bg-muted/70 flex w-full items-center gap-2.5 rounded-sm border p-2 text-left disabled:pointer-events-none" disabled={!spoolman} title="Change the spool" onclick={() => openPicker(null)}>
							<Reel pct={single.pct} color={single.color} label="1" size={reelSize} />
							<div class="min-w-0 text-xs leading-tight">
								<div class="font-semibold break-words">
									{single.material} · {#if single.estimated}<span aria-hidden="true">≈ </span><span class="sr-only">about </span>{/if}{single.grams} g / {single.total} g
									{#if single.none}<Badge variant="secondary" class="ml-1 h-4 bg-danger/20 px-1.5 text-3xs text-danger">Empty</Badge>
									{:else if single.low}<Badge variant="secondary" class="ml-1 h-4 bg-warning/20 px-1.5 text-3xs text-warning">Low</Badge>{/if}
								</div>
								<div class="text-muted-foreground break-words">{single.name}</div>
							</div>
						</button>
					{:else}
						<button class="text-muted-foreground hover:bg-accent hover:text-foreground flex w-full items-center justify-center rounded-sm border border-dashed p-3 text-sm" onclick={() => openPicker(null)}>
							No spool assigned · Assign
						</button>
					{/if}
					{#if estimating}
						<p class="text-muted-foreground mt-1.5 text-3xs">≈ Estimated while it prints. The real weight follows when the print ends.</p>
					{/if}
				</Card.Content>
			{/if}

			<div class="temps-row grid grid-cols-3 gap-2 px-4 py-3">
				{#each temps as t (t.label)}
					{@const h = heat(t)}
					<div>
						<div class="text-muted-foreground text-xs">{t.label}</div>
						<div class="text-lg font-semibold tabular-nums {h.tone}">{p.connected && t.now != null ? Math.round(t.now) : '—'}°</div>
						<div class="text-muted-foreground text-2xs">{h.note}</div>
					</div>
				{/each}
			</div>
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
	.detail-col > .temps-row {
		border-top: 1px solid var(--border);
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

	/* A planned event on the progress bar: taller than the bar, with a dark edge on any colour. */
	.tick {
		position: absolute;
		top: -4px;
		width: 4px;
		height: 14px;
		translate: -50% 0;
		border-radius: 2px;
		box-shadow: 0 0 0 1.5px var(--background);
	}

	.tick-colour {
		background: var(--swatch, var(--muted-foreground));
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

	.lines:not(:has(> :global(li))) {
		display: none;
	}

	/* The model follows the card's width like everything else: the short name on a phone-sized
	   card, the vendor and full model once there is room beside the printer name. */
	.model-full {
		display: none;
	}

	@container (min-width: 420px) {
		.model-full {
			display: inline;
		}

		.model-short {
			display: none;
		}
	}

	/* Wide card: picture + controls on the left, spools and temperatures on the right. */
	@container (min-width: 560px) {
		.card-body {
			display: grid;
			grid-template-columns: minmax(0, 1.65fr) minmax(250px, 1fr);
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

		.detail-col > .temps-row {
			margin-top: auto;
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
