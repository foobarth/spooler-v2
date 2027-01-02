// Where each feature's longer guidance lives in the guide.
export const GUIDE_BASE = 'https://spooler-v2.github.io/guide/';

export const FEATURE_GUIDES: Record<string, string> = {
	camera: 'camera/',
	print_snapshot: 'camera/#print-pictures',
	spaghetti_detection: 'camera/#spaghetti-detection',
	dataset_collection: 'camera/#picture-collection',
	mqtt_integration: 'integrations/#mqtt-and-home-assistant',
	spoolman: 'integrations/#spoolman-connection',
	canvas_autolink: 'spools/#canvas-auto-link',
	job_queue: 'printing/#the-print-queue',
	print_requests: 'printing/#print-requests',
	slicer_upload: 'slicers/',
	advanced_control: 'printers/#advanced-control',
	webhook_buttons: 'integrations/#webhook-buttons',
	backup: 'backup/',
	notifications: 'notifications/',
	notify_webpush: 'notifications/',
	notify_mqtt: 'api/#webhook-payload',
	statistics: 'history/',
	service_log: 'printers/#service-logbook',
	external_api: 'api/',
	update_check: 'getting-started/#updating',
	file_upload: 'printers/#files-on-the-printer',
	report_problem: 'getting-started/#something-doesnt-work'
};

export const featureGuideUrl = (key: string) =>
	GUIDE_BASE + (FEATURE_GUIDES[key] ?? '');
