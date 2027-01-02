// Config-field groups for the Integrations settings pages. Each page picks
// only the groups it owns; the Python reachability test checks every config
// field prefix is claimed by a group here.
export type IntegrationGroup = {
	title: string;
	prefix: string;
	test: string | null;
	help: string;
	/** Safety or privacy note kept visible inline while the longer help is collapsed. */
	note?: string;
	/** Feature that turns this group's fields on and off. */
	feature?: string;
	/** Boolean config field inside the group that turns the rest on and off. */
	enabledField?: string;
	/** Short hint shown in the footer while enabledField is off. */
	offHint?: string;
	/** Field keys kept behind the local "Show advanced" disclosure. */
	advanced?: string[];
};

export const MQTT_GROUP: IntegrationGroup = {
	title: 'MQTT',
	prefix: 'mqtt.',
	test: null,
	feature: 'mqtt_integration',
	advanced: ['mqtt.tls_ca', 'mqtt.camera_interval'],
	help: 'Publishes your printers to your own MQTT broker (mqtt:// for plain connections, mqtts:// for TLS — for example mqtts://mosquitto:8883) — status, temperatures, progress, filament and the snapshot camera, readable by any MQTT consumer. The camera takes a picture on every status change (rapid bursts coalesce into one picture), refreshes at a configurable cadence while a print is running, and rests between prints. Home Assistant discovery is optional (toggle below); notifications can also ride this connection (Settings → Notifications → MQTT).'
};

export const SPOOLMAN_GROUP: IntegrationGroup = {
	title: 'Spoolman',
	prefix: 'spoolman.',
	test: 'spoolman',
	feature: 'spoolman',
	advanced: ['spoolman.auth_user', 'spoolman.auth_pass', 'spoolman.external_url'],
	help: ''
};

export const SLICER_GROUP: IntegrationGroup = {
	title: 'Slicer',
	prefix: 'slicer.',
	test: null,
	feature: 'slicer_upload',
	help: ''
};

export const QUIET_HOURS_GROUP: IntegrationGroup = {
	title: 'Quiet hours',
	prefix: 'quiet_hours.',
	test: null,
	enabledField: 'quiet_hours.enabled',
	offHint: 'Turn this on to set the window.',
	note: 'A print already running is never paused or stopped.',
	help: 'One shared wall-clock window for the queue and auto power-off. Turn on "Queue starts only inside quiet hours" to make the print queue start a job only inside the window and only when its estimated time including warm-up and the usual overrun fits before the end; a print already running is never paused or stopped. Power buttons with auto-off set to "Only during quiet hours" arm only when a print ends inside the window, and cancel if the switch-off would fall after it ends. Set start after end for a window that crosses midnight; leave the time zone empty to use the server\'s own local zone.'
};

export const OBICO_GROUP: IntegrationGroup = {
	title: 'Spaghetti detection (Obico)',
	prefix: 'spaghetti.',
	test: 'spaghetti',
	feature: 'spaghetti_detection',
	advanced: ['spaghetti.threshold', 'spaghetti.frames', 'spaghetti.interval_s'],
	help: "Run Obico's ML API as its own container, give its address here, and the address Spooler has as seen from that container (for example http://spooler:8080 in the same Docker network). Then turn on Spaghetti detection above and 'Possible print failure' under Settings → Notifications."
};

export const DATASET_GROUP: IntegrationGroup = {
	title: 'Picture collection',
	prefix: 'dataset.',
	test: null,
	feature: 'dataset_collection',
	note: 'Pictures stay on your machine; nothing is shared unless you choose.',
	help: "Saves camera pictures during prints to a folder you choose. Spooler's developer is considering building a print-failure (spaghetti) detector made specifically for Elegoo Centauri printers, and these pictures could help train it. Nothing is ever sent automatically: the pictures stay on your own machine, and you decide whether to share some. If you would like to, open an issue on Spooler's GitHub page and we will work out how. Turn it on above. While a print runs, each printer card gets two buttons (Looks OK / Failing now) to mark what you see; marked pictures are the most useful. In Docker, choose a folder that is mounted from the host (for example add - /home/you/print-dataset:/dataset under volumes and enter /dataset here), otherwise the pictures are lost when the container is rebuilt."
};
