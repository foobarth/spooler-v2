<script lang="ts">
	// Appearance: how Spooler looks on this device.
	import * as Card from '#lib/components/ui/card/index.js';
	import * as Tabs from '#lib/components/ui/tabs/index.js';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import { theme, type ThemeMode } from '#lib/spooler/theme.svelte.js';
</script>

<SettingsHeader title="Appearance" description="How Spooler looks on this device." />

<div class="max-w-2xl space-y-2">
	<h2 class="text-muted-foreground px-1 text-xs font-medium tracking-wider uppercase">Theme</h2>
	<Card.Root class="gap-0 py-0">
		<div class="flex flex-wrap items-center gap-3 px-4 py-3">
			<div class="min-w-0 flex-1">
				<div class="text-sm font-medium">Theme</div>
				<div class="text-muted-foreground text-xs">System follows your browser or operating system setting.</div>
			</div>
			<Tabs.Root value={theme.mode} onValueChange={(v) => theme.set(v as ThemeMode)}>
				<Tabs.List aria-label="Theme">
					<Tabs.Trigger value="system">System</Tabs.Trigger>
					<Tabs.Trigger value="light">Light</Tabs.Trigger>
					<Tabs.Trigger value="dark">Dark</Tabs.Trigger>
				</Tabs.List>
			</Tabs.Root>
		</div>
	</Card.Root>
	<p class="text-muted-foreground px-1 text-xs">This setting is stored in this browser. Other devices keep their own choice.</p>
</div>
