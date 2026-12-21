<script lang="ts">
	// First-run setup checklist (#376): the admin's "Set up Spooler" card on the dashboard,
	// with "What else is here" next to it. Steps tick off from what is configured
	// (onboarding.ts); every action reuses an existing page or the add-printer dialog.
	import { resolve } from '$app/paths';
	import { toast } from 'svelte-sonner';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Progress } from '#lib/components/ui/progress/index.js';
	import * as Card from '#lib/components/ui/card/index.js';
	import { live } from '#lib/spooler/live.svelte.js';
	import { checklist, setOnboardingDone, type OnboardingStatus, type StepKey } from '#lib/spooler/onboarding.js';
	import {
		Check, ChevronDown, X, Search, Plus, ListOrdered, ChartLine, Pause, Disc3, KeyRound,
		Archive, Puzzle, FileSearch, House, BookOpen
	} from '@lucide/svelte';

	let { status = $bindable() }: { status: OnboardingStatus } = $props();

	const list = $derived(checklist(status));
	let open = $state<StepKey | null>(null);
	let picked = $state(false);
	// Until the admin opens a step, the first one that is not done is open.
	const shown = $derived(picked ? open : list.firstOpen);
	let saving = $state(false);

	const TEXT: Record<StepKey, { title: string; body: string }> = {
		printer: { title: 'Add your first printer', body: 'Spooler looks for printers on the same network. Make sure the printer is on.' },
		spoolman: { title: 'Track filament with Spoolman', body: 'Connect your Spoolman server so each print takes filament from the right spool.' },
		notifications: { title: 'Get notified', body: 'Pick a channel such as Telegram, ntfy or Discord, and send a test message.' },
		users: { title: 'Invite the people who print', body: 'Give family or colleagues their own sign-in and role. You can do this any time.' }
	};
	const LINKS: Record<Exclude<StepKey, 'printer'>, { label: string; href: string }> = {
		spoolman: { label: 'Connect Spoolman', href: resolve('/settings/integrations') },
		notifications: { label: 'Choose a channel', href: resolve('/settings/notifications') },
		users: { label: 'Invite someone', href: resolve('/settings/users') }
	};
	const firstPrinter = $derived(Object.values(live.printers)[0]);

	const FEATURES = [
		{ icon: ListOrdered, title: 'Queue and scheduling', body: 'Line up prints and see when each printer is free.', href: resolve('/queue') },
		{ icon: ChartLine, title: 'History and statistics', body: 'Every print, its filament and its cost.', href: resolve('/stats') },
		{ icon: Pause, title: 'Planned pauses', body: 'Pauses from the slicer show on the card before they come.', href: 'https://spooler-v2.github.io/guide/printers/' },
		{ icon: Disc3, title: 'Spools', body: 'What each print took from which spool.', href: resolve('/spools') },
		{ icon: KeyRound, title: 'Access and API keys', body: 'Roles for people, keys for slicers and dashboards.', href: resolve('/settings/api') },
		{ icon: Archive, title: 'Backups', body: 'Download or schedule a backup of everything.', href: resolve('/settings/backup') },
		{ icon: Puzzle, title: 'Plugins', body: 'Add features without changing Spooler.', href: resolve('/settings/plugins') },
		{ icon: FileSearch, title: 'Forensics', body: 'Find out what went wrong with a print.', href: resolve('/settings/forensics') },
		{ icon: House, title: 'Home Assistant', body: 'Your printers as devices over MQTT.', href: resolve('/settings/integrations') }
	];

	function toggle(key: StepKey) {
		picked = true;
		open = shown === key ? null : key;
	}

	async function finish(how: 'dismiss' | 'done') {
		saving = true;
		try {
			status = await setOnboardingDone(true);
			toast.success(how === 'done' ? 'Setup finished' : 'Setup hidden. Settings → Run setup again brings it back.');
		} catch (e) {
			toast.error((e as Error).message);
		} finally {
			saving = false;
		}
	}
</script>

<div class="mb-4 grid items-start gap-4 md:mb-6 lg:grid-cols-[1.3fr_1fr]">
	<Card.Root>
		<Card.Header>
			<Card.Title><h2 id="setup-title">Set up Spooler</h2></Card.Title>
			<Card.Description>Only you see this. It goes away when you finish or dismiss it.</Card.Description>
			<Card.Action>
				<Button variant="ghost" size="icon" aria-label="Dismiss setup" disabled={saving} onclick={() => finish('dismiss')}><X /></Button>
			</Card.Action>
		</Card.Header>
		<Card.Content>
			<div class="flex items-center gap-3">
				<Progress class="w-32" value={list.done} max={list.total} aria-labelledby="setup-progress" />
				<span id="setup-progress" class="text-muted-foreground text-xs">{list.done} of {list.total} done</span>
			</div>
			<ul class="mt-3 border-t" aria-labelledby="setup-title">
				{#each list.items as item (item.key)}
					<li class="border-b">
						<button
							type="button"
							class="hover:bg-muted/50 flex min-h-12 w-full cursor-pointer items-center gap-3 rounded-lg px-1 py-2.5 text-left text-sm"
							aria-expanded={shown === item.key}
							aria-controls="setup-{item.key}"
							onclick={() => toggle(item.key)}
						>
							{#if item.done}
								<span class="bg-success text-card grid size-5 shrink-0 place-items-center rounded-full"><Check class="size-3.5" /></span>
							{:else}
								<span class="border-input size-5 shrink-0 rounded-full border-[1.5px]"></span>
							{/if}
							<span class="min-w-0 flex-1 {item.done ? 'text-muted-foreground' : ''}">
								{TEXT[item.key].title}<span class="sr-only">{item.done ? ', done' : ', not done yet'}</span>
							</span>
							{#if item.optional}<Badge variant="secondary">Optional</Badge>{/if}
							<ChevronDown class="text-muted-foreground size-4 shrink-0 transition-transform {shown === item.key ? 'rotate-180' : ''}" />
						</button>
						{#if shown === item.key}
							<div id="setup-{item.key}" class="space-y-2 pb-3 pl-9 text-sm">
								{#if item.key === 'printer'}
									{#if item.done && firstPrinter}
										<p class="text-muted-foreground">{firstPrinter.name} is added{firstPrinter.connected ? ' and online' : ''}. Its card is below.</p>
									{:else}
										<p class="text-muted-foreground">{TEXT.printer.body}</p>
										<div class="flex flex-wrap gap-2">
											<Button disabled={live.scanning} onclick={() => (live.addPrinter = { scan: true })}><Search />{live.scanning ? 'Looking…' : 'Find printers'}</Button>
											<Button variant="outline" onclick={() => (live.addPrinter = {})}><Plus />Add by address</Button>
										</div>
									{/if}
								{:else}
									<p class="text-muted-foreground">{TEXT[item.key].body}</p>
									<Button variant="outline" href={LINKS[item.key].href}>{item.done ? 'Open settings' : LINKS[item.key].label}</Button>
								{/if}
							</div>
						{/if}
					</li>
				{/each}
			</ul>
			{#if list.allDone}
				<div class="mt-3 flex flex-wrap items-center gap-3">
					<span class="text-success flex-1 text-sm font-medium">All set.</span>
					<Button disabled={saving} onclick={() => finish('done')}>Finish setup</Button>
				</div>
			{/if}
		</Card.Content>
	</Card.Root>

	<Card.Root>
		<Card.Header>
			<Card.Title><h2>What else is here</h2></Card.Title>
			<Card.Description>Come back to these when you need them.</Card.Description>
		</Card.Header>
		<Card.Content>
			<ul class="grid gap-1 sm:grid-cols-2 lg:grid-cols-1 xl:grid-cols-2">
				{#each FEATURES as f (f.title)}
					<li>
						<a class="hover:bg-muted/50 flex gap-3 rounded-lg p-2 text-sm" href={f.href} {...f.href.startsWith('http') ? { target: '_blank', rel: 'noopener' } : {}}>
							<f.icon class="text-muted-foreground mt-0.5 size-4 shrink-0" />
							<span><span class="font-medium">{f.title}</span><br /><span class="text-muted-foreground text-xs">{f.body}</span></span>
						</a>
					</li>
				{/each}
			</ul>
			<a class="text-muted-foreground mt-2 flex items-center gap-2 px-2 text-xs underline underline-offset-2 hover:no-underline" href="https://spooler-v2.github.io/guide/" target="_blank" rel="noopener"><BookOpen class="size-3.5" />The user guide</a>
		</Card.Content>
	</Card.Root>
</div>
