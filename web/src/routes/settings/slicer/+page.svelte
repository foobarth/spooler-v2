<script lang="ts">
	// Slicer and print requests: queue/upload/request switches, slicer URL and quiet hours.
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import FeaturePanel from '#lib/spooler/FeaturePanel.svelte';
	import IntegrationSettings from '#lib/spooler/IntegrationSettings.svelte';
	import { SLICER_GROUP, QUIET_HOURS_GROUP } from '#lib/spooler/integration-groups.js';

	const GROUPS = [SLICER_GROUP];
</script>

<SettingsHeader title="Slicer &amp; print requests" description="Receiving files from slicers and requests from other people." />

<div class="max-w-2xl space-y-6">
	<section class="space-y-2">
		<h2 class="text-muted-foreground px-1 text-xs font-medium tracking-wider uppercase">Queue and requests</h2>
		<FeaturePanel keys={['job_queue', 'slicer_upload', 'print_requests']} />
	</section>
	<section class="space-y-2">
		<h2 class="text-muted-foreground px-1 text-xs font-medium tracking-wider uppercase">Slicer</h2>
		<IntegrationSettings groups={GROUPS} />
	</section>
	<section class="space-y-2">
		<h2 class="text-muted-foreground px-1 text-xs font-medium tracking-wider uppercase">Quiet hours</h2>
		<IntegrationSettings groups={[QUIET_HOURS_GROUP]} />
	</section>
</div>
