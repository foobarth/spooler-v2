<script lang="ts">
	// Appearance: how Spooler looks on this device.
	import * as Card from '#lib/components/ui/card/index.js';
	import * as Tabs from '#lib/components/ui/tabs/index.js';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import { theme, type ThemeMode } from '#lib/spooler/theme.svelte.js';
</script>

<SettingsHeader title="Appearance" description="How Spooler looks on this device." />

<Card.Root class="max-w-md">
	<Card.Header><Card.Title class="text-base">Theme</Card.Title></Card.Header>
	<Card.Content class="space-y-3">
		<div class="flex flex-wrap items-center gap-3">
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
		<p class="text-muted-foreground text-xs">This setting is stored in this browser. Other devices keep their own choice.</p>
	</Card.Content>
</Card.Root>
