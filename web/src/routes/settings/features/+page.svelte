<script lang="ts">
	// Optional modules: features that have no settings page of their own.
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import FeaturePanel from '#lib/spooler/FeaturePanel.svelte';
</script>

<SettingsHeader title="Optional modules" description="Optional features without their own settings page." />

<FeaturePanel keys={['statistics', 'service_log']} />
