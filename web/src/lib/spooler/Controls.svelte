<script lang="ts">
	import * as AlertDialog from '#lib/components/ui/alert-dialog/index.js';
	import { Button, buttonVariants } from '#lib/components/ui/button/index.js';
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import * as Select from '#lib/components/ui/select/index.js';
	import type { Snippet } from 'svelte';
	import { Pause, Play, Square, Lightbulb, Power, Timer, TimerOff, SlidersHorizontal, Ellipsis, FolderOpen, Gauge, Settings, Undo2 } from '@lucide/svelte';
	import { live } from './live.svelte';
	import { ask } from './confirm.svelte';
	import { pluginUi } from './plugin-ui.svelte';
	import { pluginIcon } from './plugin-icons';
	import type { UIComponent, UIItem } from './plugin-ui';
	import type { Printer } from './models';
	import { SPEED_MODES, autoOffCanArm, effectiveSpeed, isActive, isPaused, isPrinting, isStale, nozzlePowerRisk, powerButtonHint, speed } from './view';

	type CardAction = { item: UIItem; data: Extract<UIComponent, { component: 'button' }>['data'] };

	// children sit between the controls and the rest: messages below the row, so it keeps its place.
	let { p, children }: { p: Printer; children?: Snippet } = $props();

	const pluginActions = $derived(
		pluginUi.of('printer.card.actions', p.id).flatMap((item) =>
			item.components
				.filter((c): c is Extract<UIComponent, { component: 'button' }> => c.component === 'button')
				.map((c) => ({ item, data: c.data }))
		)
	);

	const printing = $derived(isPrinting(p));
	const paused = $derived(isPaused(p));
	const lightOn = $derived(live.lightOn(p));
	const pct = $derived(speed(p));
	// A speed set elsewhere (75 % on the printer) shows as that number, never as a mode it isn't.
	const mode = $derived(SPEED_MODES.find(([value]) => value === pct));
	// What the user just picked; the printer's reported speed wins after.
	let picked = $state<number | null>(null);
	$effect(() => {
		pct;
		picked = null;
	});
	const shownMode = $derived(picked == null ? mode : SPEED_MODES.find(([value]) => value === picked));
	const pickSpeed = (v: string) => {
		const value = Number(v);
		if (!value || value === pct) return;
		picked = value;
		live.setSpeed(p.id, value);
	};
	// PrintSpeed is the last move's feed in mm/s before the speed factor; the factor scales it.
	const realSpeed = $derived(effectiveSpeed(p));
	const speedTitle = $derived(
		shownMode
			? `${shownMode[1]} · ${realSpeed != null ? `${realSpeed} mm/s` : `${shownMode[0]}%`}`
			: realSpeed != null
				? `${realSpeed} mm/s`
				: 'Print speed'
	);
	const webhooks = $derived(
		live.enabled('webhook_buttons') ? live.buttons.filter((b) => (b.kind ?? 'webhook') !== 'power' && b.placement === p.id) : []
	);
	// The power button stays usable while the printer is offline: switching it on is the point.
	// A built-in vendor knows its switch state; a custom webhook has no readable state/auto-off.
	const power = $derived(live.enabled('webhook_buttons') ? live.buttons.find((b) => b.kind === 'power' && b.placement === p.id) : undefined);
	const powerState = $derived(power ? (live.buttonStates[power.id] ?? 'unknown') : 'unknown');
	const autoOff = $derived(power ? live.autoOffStates[power.id] : undefined);
	const autoOffEnabled = $derived(!!power?.auto_off);
	const vendorPower = $derived(!!power && (power.vendor ?? 'custom') !== 'custom');
	const quietHoursOnly = $derived(power?.auto_off_mode === 'quiet_hours');
	const busy = $derived(isActive(p));
	const autoOffAvailable = $derived(!!power && vendorPower && autoOffCanArm(power.auto_off, power.auto_off_mode, live.quietHours?.open));
	const powerMenu = $derived<'busy' | 'pending' | 'state' | null>(autoOff ? 'pending' : busy ? (autoOffAvailable ? 'busy' : null) : vendorPower && powerState === 'unknown' ? 'state' : null);
	const autoOffSkipped = $derived(!!power && powerMenu === 'busy' && !!live.autoOffSkipped[power.id]);
	const powerDisabled = $derived(busy && !powerMenu);
	const powerHint = $derived.by(() => {
		const base = powerButtonHint(powerState, autoOff, autoOffEnabled, power?.auto_off_delay_min, powerDisabled, quietHoursOnly, autoOffSkipped);
		if (powerMenu === 'busy') return `${base} · press for auto-off options`;
		if (powerMenu === 'state') return `${base} · press to choose`;
		if (powerDisabled && autoOffEnabled && vendorPower && quietHoursOnly) return `${base} · auto-off runs only if this print ends inside quiet hours`;
		return base;
	});
	const powerClass = $derived(
		`relative size-9 shrink-0 rounded-sm ${powerState === 'on' ? 'bg-success/15' : ''} ${autoOff ? 'animate-pulse bg-warning/15' : ''} ${powerDisabled ? 'cursor-not-allowed opacity-50' : ''}`
	);
	const nozzleThreshold = $derived(live.nozzleCooledThreshold || 50);
	const nozzleRisk = $derived(nozzlePowerRisk(p.nozzle_temp, p.connected, isStale(p, live.serverNow()), nozzleThreshold));

	function sendPower(on: boolean) {
		if (power) live.setPower(power.id, p.id, on);
	}
	async function requestPowerOn() {
		if (!power) return;
		if (power.confirm && !(await ask({ title: `Turn on ${p.name}?`, description: 'This switches the smart plug on.', action: 'Turn on' }))) return;
		sendPower(true);
	}
	async function requestPowerOff(custom = false, forceConfirm = false) {
		if (!power) return;
		if (custom) {
			if (nozzleRisk === 'hot') {
				if (!(await ask({
					title: `Power off ${p.name} while the nozzle is hot?`,
					description: `The nozzle is still at ${Math.round(p.nozzle_temp ?? 0)} °C (safe threshold ${Math.round(nozzleThreshold)} °C). Switching the plug off stops the hotend fan; a hot nozzle can heat-creep and clog the hotend. Let the controlled cooldown finish before switching off. This confirmation combines the nozzle warning with Ask before sending.`,
					action: 'Power off anyway', cancel: 'Wait for cooling', destructive: true
				}))) return;
				sendPower(false);
				return;
			}
			if (power.confirm && !(await ask({ title: `Run “${power.label || 'Power'}”?`, description: `This sends the configured request for ${p.name}.`, action: 'Run' }))) return;
			sendPower(false);
			return;
		}
		if (nozzleRisk === 'hot') {
			if (!(await ask({
				title: `Power off ${p.name} while the nozzle is hot?`,
				description: `The nozzle is still at ${Math.round(p.nozzle_temp ?? 0)} °C (safe threshold ${Math.round(nozzleThreshold)} °C). Switching the plug off stops the hotend fan; a hot nozzle can heat-creep and clog the hotend. Let the controlled cooldown finish before switching off.`,
				action: 'Power off anyway', cancel: 'Wait for cooling', destructive: true
			}))) return;
			sendPower(false);
			return;
		}
		if (nozzleRisk === 'unknown') {
			if (!(await ask({
				title: `Power off ${p.name} without a temperature reading?`,
				description: 'Spooler cannot read the nozzle temperature right now, so it cannot confirm the nozzle is cool. Switching the plug off stops the hotend fan; a hot nozzle can heat-creep and clog the hotend. Let the controlled cooldown finish before switching off.',
				action: 'Power off anyway', cancel: 'Wait for cooling', destructive: true
			}))) return;
			sendPower(false);
			return;
		}
		if ((power.confirm || forceConfirm) && !(await ask({
			title: `Turn off ${p.name}?`,
			description: `This switches the smart plug off. The nozzle is at ${Math.round(p.nozzle_temp ?? 0)} °C, below the ${Math.round(nozzleThreshold)} °C cooldown threshold.`,
			action: 'Turn off', destructive: true
		}))) return;
		sendPower(false);
	}
	function onPowerClick() {
		if (!power || powerDisabled) return;
		if (!vendorPower) {
			void requestPowerOff(true);
			return;
		}
		if (powerState === 'off') void requestPowerOn();
		else void requestPowerOff(false);
	}
	async function askGeneralOff() {
		if (!power) return;
		if (!(await ask({
			title: `Turn off auto-off for “${power.label || 'Power'}”?`,
			description: 'Auto-off will not run after future prints until you turn it back on under Settings → Buttons. Turning it off also cancels any pending switch-off.',
			action: 'Turn off auto-off'
		}))) return;
		live.setAutoOff(power.id, false);
	}
	// bits-ui's Action button doesn't close the dialog by itself.
	let confirmStop = $state(false);
	const standard = 'shrink-0 rounded-sm';
</script>

{#snippet actionButton(a: CardAction)}
	{@const Icon = pluginIcon(a.data.icon)}
	{@const id = `${a.item.plugin_id}/${a.data.action}/${a.item.key}`}
	<Button variant="secondary" size="sm" class="rounded-sm" disabled={pluginUi.busy[id]}
		onclick={() => pluginUi.press(a.item, a.data.action, a.data.label, a.data.confirm)}>
		{#if Icon}<Icon aria-hidden="true" />{/if}{a.data.label}
	</Button>
{/snippet}

{#snippet powerFace()}
	<Power class="size-4 {powerState === 'on' ? 'text-success' : powerState === 'off' ? 'text-muted-foreground' : ''}" />
	{#if autoOffEnabled || autoOff}{@const Badge = autoOffSkipped ? TimerOff : Timer}<Badge aria-hidden="true" class="absolute -right-1.5 -top-1.5 size-3.5 rounded-full p-0.5 {autoOff ? 'bg-warning text-background' : 'bg-muted text-muted-foreground'}" />{/if}
{/snippet}

<!-- Power at the far left, light and advanced control at the far right; what the print needs sits next to it. -->
<div class="control-row flex items-center px-4 py-3">
	{#if power}
		{#if powerMenu}
			<DropdownMenu.Root>
				<DropdownMenu.Trigger>
					{#snippet child({ props })}
						<Button {...props} variant="ghost" size="icon" class={powerClass} aria-label="{power.label || 'Power'}: {powerHint}" aria-pressed={powerState === 'on' ? true : powerState === 'off' ? false : 'mixed'} title="{power.label || 'Power'}: {powerHint}">
							{@render powerFace()}
						</Button>
					{/snippet}
				</DropdownMenu.Trigger>
				<DropdownMenu.Content align="start" class="w-72">
					<DropdownMenu.Label class="text-muted-foreground px-2 py-1.5 text-xs font-semibold">{p.name} · {powerMenu === 'busy' ? 'Printing' : powerMenu === 'pending' ? 'Automatic switch-off pending' : 'Switch state unknown'}</DropdownMenu.Label>
					{#if autoOffSkipped}
						<DropdownMenu.Label class="flex items-center gap-2 px-2 py-1.5 text-sm font-medium"><TimerOff class="text-muted-foreground size-4" aria-hidden="true" />Auto-off skipped for this print</DropdownMenu.Label>
						<DropdownMenu.Item onSelect={() => power && live.skipAutoOff(power.id, p.id, false)}>
							<Undo2 class="text-muted-foreground size-4" aria-hidden="true" />
							<span class="flex min-w-0 flex-col"><span>Undo skip</span><span class="text-muted-foreground text-2xs">Run auto-off after this print as usual</span></span>
						</DropdownMenu.Item>
					{:else if powerMenu === 'busy'}
						<DropdownMenu.Item onSelect={() => power && live.skipAutoOff(power.id, p.id)}>
							<Timer class="text-muted-foreground size-4" aria-hidden="true" />
							<span class="flex min-w-0 flex-col"><span>Skip auto-off after this print</span><span class="text-muted-foreground text-2xs">Keep the plug on when this print ends; auto-off stays on for later prints</span></span>
						</DropdownMenu.Item>
					{:else if powerMenu === 'pending'}
						<DropdownMenu.Item onSelect={() => power && live.send({ action: 'cancel_auto_off', button_id: power.id })}>
							<Timer class="text-muted-foreground size-4" aria-hidden="true" />
							<span class="flex min-w-0 flex-col"><span>Cancel automatic switch-off</span><span class="text-muted-foreground text-2xs">Keep the printer on; auto-off stays on for later prints</span></span>
						</DropdownMenu.Item>
					{:else}
						<DropdownMenu.Item onSelect={() => void requestPowerOn()}>
							<Power class="text-muted-foreground size-4" aria-hidden="true" />
							<span class="flex min-w-0 flex-col"><span>Turn on</span><span class="text-muted-foreground text-2xs">Switch the plug on explicitly</span></span>
						</DropdownMenu.Item>
						<DropdownMenu.Item onSelect={() => void requestPowerOff(false, true)}>
							<Power class="text-danger size-4" aria-hidden="true" />
							<span class="flex min-w-0 flex-col"><span>Turn off</span><span class="text-muted-foreground text-2xs">Switch the plug off (asks first)</span></span>
						</DropdownMenu.Item>
					{/if}
					{#if powerMenu !== 'state' && live.perms.includes('settings.manage')}
						<DropdownMenu.Item onSelect={() => void askGeneralOff()}>
							<Settings class="text-muted-foreground size-4" aria-hidden="true" />
							<span class="flex min-w-0 flex-col"><span>Turn off auto-off in general</span><span class="text-muted-foreground text-2xs">Change this button in Settings → Buttons</span></span>
						</DropdownMenu.Item>
					{/if}
				</DropdownMenu.Content>
			</DropdownMenu.Root>
		{:else}
			<Button
				variant="ghost"
				size="icon"
				class={powerClass}
				aria-disabled={powerDisabled}
				aria-label="{power.label || 'Power'}: {powerHint}"
				aria-pressed={powerState === 'on' ? true : powerState === 'off' ? false : 'mixed'}
				title="{power.label || 'Power'}: {powerHint}"
				onclick={onPowerClick}
			>
				{@render powerFace()}
			</Button>
		{/if}
	{/if}

	{#if printing}
		<Button variant="secondary" class={standard} onclick={() => live.action(p.id, 'pause')}><Pause /><span class="@max-[739px]:sr-only">Pause</span></Button>
	{:else if paused}
		<Button class={standard} onclick={() => live.action(p.id, 'resume')}><Play /><span class="@max-[739px]:sr-only">Resume</span></Button>
	{/if}

	{#if printing || paused}
		<AlertDialog.Root bind:open={confirmStop}>
			<AlertDialog.Trigger class={buttonVariants({ variant: 'destructive', class: standard })}><Square /><span class="@max-[739px]:sr-only">Stop</span></AlertDialog.Trigger>
			<AlertDialog.Content>
				<AlertDialog.Header>
					<AlertDialog.Title>Stop the print on {p.name}?</AlertDialog.Title>
					<AlertDialog.Description>{p.filename || 'The current print'} is stopped. This cannot be undone.</AlertDialog.Description>
				</AlertDialog.Header>
				<AlertDialog.Footer>
					<AlertDialog.Cancel>Keep printing</AlertDialog.Cancel>
					<AlertDialog.Action class={buttonVariants({ variant: 'destructive' })} onclick={() => {
						live.action(p.id, 'stop');
						confirmStop = false;
					}}>Stop print</AlertDialog.Action>
				</AlertDialog.Footer>
			</AlertDialog.Content>
		</AlertDialog.Root>
	{/if}

	{#if !isActive(p)}
		<Button class={standard} disabled={!p.connected} onclick={() => live.openFiles(p.id)}><FolderOpen /><span class="@max-[739px]:sr-only">Print a file</span></Button>
	{:else if !printing && !paused}
		<div class="flex-1"></div>
	{/if}

	{#if printing || paused}
		<Select.Root type="single" value={shownMode ? String(shownMode[0]) : ''} onValueChange={pickSpeed} disabled={!p.connected}>
			<Select.Trigger class="shrink-0 gap-1 rounded-sm border-transparent bg-transparent px-2 tabular-nums shadow-none hover:bg-muted dark:bg-transparent dark:hover:bg-muted/50 {pct != null && pct !== 100 ? 'bg-primary/10 text-primary-ink hover:bg-primary/15' : 'text-muted-foreground'}"
				aria-label="Print speed" title={speedTitle}>
				<Gauge class="size-4" />
				<span>{pct == null ? '—' : `${pct}%`}</span>
			</Select.Trigger>
			<Select.Content align="end">
				{#each SPEED_MODES as [value, label] (value)}<Select.Item value={String(value)} label="{label} {value}%">{label} {value}%</Select.Item>{/each}
			</Select.Content>
		</Select.Root>
	{/if}

	<div class="ml-auto flex shrink-0 items-center gap-1.5 @min-[360px]:gap-2">
		{#if p.supports_light !== false}
			<Button
				variant="ghost"
				size="icon"
				class="size-9 shrink-0 rounded-sm {lightOn ? 'bg-warning/15' : ''}"
				disabled={!p.connected}
				aria-pressed={lightOn}
				aria-label={lightOn ? 'Light on' : 'Light off'}
				title={lightOn ? 'Light on' : 'Light off'}
				onclick={() => live.action(p.id, lightOn ? 'light_off' : 'light_on')}
			>
				<Lightbulb class="size-4 {lightOn ? 'text-warning' : 'text-muted-foreground'}" />
			</Button>
		{/if}

		{#if live.controlAvailable(p)}
			<Button variant="ghost" size="icon" class="size-9 shrink-0 rounded-sm" disabled={!p.connected} title="Advanced control" aria-label="Advanced control" onclick={() => (live.controlFor = p.id)}>
				<SlidersHorizontal class="size-4" />
			</Button>
		{/if}
	</div>
</div>

{@render children?.()}

{#if pluginActions.length}
	<div class="border-t px-4 py-2">
		<div class="plugin-actions-wide flex flex-wrap items-center gap-1.5">
			{#each pluginActions as a (a.item.plugin_id + '/' + a.data.action)}
				{@render actionButton(a)}
			{/each}
		</div>
		<div class="plugin-actions-compact">
			{@render actionButton(pluginActions[0])}
			{#if pluginActions.length > 1}
				<DropdownMenu.Root>
					<DropdownMenu.Trigger>
						{#snippet child({ props })}
							<Button {...props} variant="ghost" size="icon" class="size-8 rounded-sm" aria-label="More actions" title="More actions"><Ellipsis class="size-4" /></Button>
						{/snippet}
					</DropdownMenu.Trigger>
					<DropdownMenu.Content align="end">
						{#each pluginActions.slice(1) as a (a.item.plugin_id + '/' + a.data.action)}
							{@const Icon = pluginIcon(a.data.icon)}
							{@const id = `${a.item.plugin_id}/${a.data.action}/${a.item.key}`}
							<DropdownMenu.Item disabled={pluginUi.busy[id]} onSelect={() => pluginUi.press(a.item, a.data.action, a.data.label, a.data.confirm)}>
								{#if Icon}<Icon aria-hidden="true" />{/if}{a.data.label}
							</DropdownMenu.Item>
						{/each}
					</DropdownMenu.Content>
				</DropdownMenu.Root>
			{/if}
		</div>
	</div>
{/if}

{#if webhooks.length}
	<div class="flex flex-wrap gap-1.5 border-t px-4 py-2">
		{#each webhooks as b (b.id)}
			<Button variant="secondary" size="sm" class="rounded-sm" title={b.confirm ? 'Asks for confirmation' : undefined} onclick={() => live.runButton(b.id, p.id)}>{b.label}</Button>
		{/each}
	</div>
{/if}

<style>
	.control-row {
		gap: 0.5rem;
	}

	@container (max-width: 739px) {
		.control-row {
			gap: 0.25rem;
		}
	}

	.plugin-actions-compact {
		display: none;
		align-items: center;
		gap: 0.375rem;
	}

	/* On a phone card, one plugin action stays out and the rest sit in the "⋯" menu. */
	@container (max-width: 419px) {
		.plugin-actions-wide {
			display: none;
		}

		.plugin-actions-compact {
			display: flex;
		}
	}
</style>
