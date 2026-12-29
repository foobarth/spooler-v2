<script lang="ts">
	// Spoolman: the integration switches, connection, ledger and filament catalogue.
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import FeaturePanel from '#lib/spooler/FeaturePanel.svelte';
	import IntegrationSettings from '#lib/spooler/IntegrationSettings.svelte';
	import { SPOOLMAN_GROUP } from '#lib/spooler/integration-groups.js';

	const GROUPS = [SPOOLMAN_GROUP];
</script>

<SettingsHeader title="Spoolman" description="Filament inventory, tray linking and print deductions." />

<div class="max-w-2xl space-y-6">
	<section class="space-y-2">
		<h2 class="text-muted-foreground px-1 text-xs font-medium tracking-wider uppercase">Connection</h2>
		<FeaturePanel keys={['spoolman', 'canvas_autolink']} />
		<IntegrationSettings groups={GROUPS} />
	</section>
</div>
