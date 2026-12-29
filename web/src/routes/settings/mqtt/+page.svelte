<script lang="ts">
	// MQTT: the integration switch and broker connection settings.
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import FeaturePanel from '#lib/spooler/FeaturePanel.svelte';
	import IntegrationSettings from '#lib/spooler/IntegrationSettings.svelte';
	import { MQTT_GROUP } from '#lib/spooler/integration-groups.js';

	const GROUPS = [MQTT_GROUP];
</script>

<SettingsHeader title="MQTT" description="Publish printer status, camera and notifications to your broker." />

<div class="max-w-2xl space-y-6">
	<section class="space-y-2">
		<h2 class="text-muted-foreground px-1 text-xs font-medium tracking-wider uppercase">Integration</h2>
		<FeaturePanel keys={['mqtt_integration']} />
	</section>
	<section class="space-y-2">
		<h2 class="text-muted-foreground px-1 text-xs font-medium tracking-wider uppercase">Connection</h2>
		<IntegrationSettings groups={GROUPS} />
	</section>
</div>
