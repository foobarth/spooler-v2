<script lang="ts">
	// Settings: the grouped list on phones/tablets, and a quiet overview beside
	// the section menu on wide screens.
	import SettingsNav from '#lib/spooler/SettingsNav.svelte';
</script>

<svelte:head><title>Settings – Spooler</title></svelte:head>

<div class="mx-auto max-w-2xl lg:hidden">
	<header class="mb-4">
		<h1 class="text-xl font-semibold tracking-tight">Settings</h1>
		<p class="text-muted-foreground text-sm">Your account, printers, integrations and system.</p>
	</header>
	<SettingsNav variant="list" />
</div>

<div class="hidden max-w-2xl lg:block">
	<header class="mb-4">
		<h1 class="text-xl font-semibold tracking-tight">Settings</h1>
		<p class="text-muted-foreground text-sm">Choose a section from the menu to change your settings.</p>
	</header>
</div>
