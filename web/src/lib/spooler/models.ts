// The parts of Spooler's payloads this frontend reads. Spooler sends more;
// see PrinterConnection.to_dict() in printers/base.py for the full shape.

export type {
	CanvasTray, GcodeEvent, Printer, Reason, TraySpool
} from './api-types';

// A Spoolman spool, as /api/spoolman/api/v1/spool returns it.
export type Spool = {
	id: number;
	location?: string | null;
	remaining_weight?: number | null;
	initial_weight?: number | null;
	archived?: boolean;
	filament: {
		name?: string | null;
		material?: string | null;
		color_hex?: string | null;
		weight?: number | null;
		vendor?: { name?: string | null } | null;
	};
};

// A queue job as /api/queue sends it (job_queue.py).
export type QueueStatus = 'queued' | 'assigned' | 'printing' | 'done' | 'error' | 'stopped' | 'cancelled';
export type QueueTool = { t?: number; color?: string; name?: string; g?: number | null };
export type QueueJob = {
	id: string;
	status: QueueStatus | string;
	inbox?: boolean;
	// A waiting job: a free printer it can start on now instead of the job ready there.
	ready_on?: string | null;
	/** Why quiet hours hold this waiting job back, or null when they don't. */
	quiet_hours_wait?: string | null;
	/** A free matching printer a manual override can start this queued job on. */
	quiet_hours_override_on?: string | null;
	/** Set on the copy passed to the start dialog when starting outside quiet hours. */
	quiet_hours_override?: boolean;
	source?: 'upload' | 'printer_file' | string;
	filename?: string;
	added_at?: string;
	owner?: string | null;
	via?: string | null;
	printer_type?: string | null;
	printer_id?: string | null;
	assigned_printer_id?: string | null;
	material?: string | null;
	colour?: string | null;
	quantity?: number;
	priority?: number;
	due?: number | null;
	/** Earliest time the queue may hand this job to a printer (#327). */
	not_before?: number | null;
	/** Time it should be finished by (#327); the queue holds it until the latest start. */
	finish_by?: number | null;
	project?: string | null;
	reference?: string | null;
	note?: string | null;
	result?: 'ok' | 'failed' | null;
	error?: string | null;
	filament_warning?: string | null;
	thumbnail?: boolean | string | null;
	history_id?: string | null;
	print_id?: string | null;
	run_of?: string | null;
	gcode_filament_type?: string | null;
	print_info?: {
		print_time?: number | null;
		filament_g?: number | null;
		filament_m?: number | null;
		layers?: number | null;
		layer_height?: number | null;
		color_map?: QueueTool[];
	};
};

// A print request (print_requests.py), as /api/requests sends it.
export type PrintRequest = {
	id: string;
	title: string;
	stage: 'new' | 'approved' | 'queued' | 'printing' | 'done' | 'declined' | string;
	created_at: string;
	owner?: string | null;
	name?: string;
	email?: string;
	link?: string;
	note?: string;
	colour?: string;
	material?: string;
	quantity?: number;
	needed_by?: number | null;
	files?: { name: string; size?: number }[];
	reply?: string;
	problem?: string;
	notify?: boolean;
	job_id?: string | null;
	job?: { id: string; filename?: string; status: string; printer_id?: string | null } | null;
	estimate?: { start: number | null; end: number | null } | null;
};

// A webhook or power button (buttons.py), as this user may see it.
export type SpoolerButton = {
	id: string;
	label: string;
	kind?: 'webhook' | 'power';
	placement: string | null; // a printer id, or null for the menu
	confirm?: boolean;
	state?: 'on' | 'off' | null;
	auto_off_state?: 'armed' | 'cooling' | 'switching_off' | null;
	// What an admin (settings.manage) also gets, to edit the button.
	when?: 'any' | 'idle';
	url?: string | null;
	method?: 'GET' | 'POST' | null;
	body?: string | null;
	token?: string | null;
	vendor?: 'custom' | 'home_assistant' | 'shelly_gen2' | 'shelly_gen1';
	base_url?: string | null;
	target?: string | null;
	username?: string | null;
	password?: string | null;
	auto_off?: boolean;
	auto_off_delay_min?: number | null;
	auto_off_mode?: 'always' | 'quiet_hours';
};

// Summary of the global quiet-hours window sent with /api/queue.
export type QuietHoursSummary = {
	enabled: boolean;
	/** Whether the queue is limited to the window (quiet_hours.queue). */
	queue: boolean;
	start: string;
	end: string;
	timezone: string;
	/** Whether the window is open right now (start inclusive, end exclusive). */
	open: boolean;
};

// Answers to Detect, Load switches and Test on the button settings page.
export type PowerMessage = { type: 'power_vendor' | 'power_targets' | 'power_test'; error?: string; vendor?: string; base_url?: string; targets?: { id: string; name: string }[]; state?: string };

export type Feature = { key: string; enabled: boolean };

// Read-only storage inventory (/api/storage, storage_inventory.py).
export type StorageClass = {
	id: string;
	label: string;
	count: number;
	bytes: number;
	oldest_mtime: number | null;
	newest_mtime: number | null;
	unreadable?: number;
};

export type PrinterStorage = {
	supported: boolean;
	total_bytes: number | null;
	used_bytes: number | null;
	free_bytes: number | null;
	file_count: number | null;
};

export type StoragePrinter = {
	id: string;
	name: string;
	type: string;
	storage: PrinterStorage;
};

export type StorageReport = {
	generated_at: number;
	disk: {
		total_bytes: number | null;
		used_bytes: number | null;
		free_bytes: number | null;
	};
	classes: StorageClass[];
	printers: StoragePrinter[];
	low_free: boolean;
};

// A file on a printer (file_list), with what the printer or the file says about it.
export type PrinterFile = {
	name?: string;
	path: string;
	size?: number;
	is_dir?: boolean;
	print_time?: number;
	layers?: number;
	filament_g?: number;
	filament_mm?: number | null;
	color_map?: { t: number; color?: string; name?: string }[];
};

export type FileInfo = {
	printer_id: string;
	filename: string;
	thumbnail_b64?: string;
	print_time?: number;
	layers?: number;
	filament_g?: number;
	color_map?: PrinterFile['color_map'];
};
