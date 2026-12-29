<script lang="ts">
	// Camera and monitoring: camera/picture/failure-detection switches, Obico and picture collection.
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import FeaturePanel from '#lib/spooler/FeaturePanel.svelte';
	import IntegrationSettings from '#lib/spooler/IntegrationSettings.svelte';
	import { OBICO_GROUP, DATASET_GROUP } from '#lib/spooler/integration-groups.js';

	const GROUPS = [OBICO_GROUP];
</script>

<SettingsHeader title="Camera &amp; monitoring" description="Camera, print pictures and failure detection." />

<div class="max-w-2xl space-y-6">
	<section class="space-y-2">
		<h2 class="text-muted-foreground px-1 text-xs font-medium tracking-wider uppercase">Camera</h2>
		<FeaturePanel keys={['camera', 'print_snapshot']} />
	</section>
	<section class="space-y-2">
		<h2 class="text-muted-foreground px-1 text-xs font-medium tracking-wider uppercase">Failure detection</h2>
		<FeaturePanel keys={['spaghetti_detection']} />
		<IntegrationSettings groups={GROUPS} />
	</section>
	<section class="space-y-2">
		<h2 class="text-muted-foreground px-1 text-xs font-medium tracking-wider uppercase">Picture collection</h2>
		<FeaturePanel keys={['dataset_collection']} />
		<IntegrationSettings groups={[DATASET_GROUP]} />
	</section>
</div>
