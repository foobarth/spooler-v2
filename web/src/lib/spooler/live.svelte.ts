// Live state from Spooler: the same WebSocket and API the current frontend
// (the previous interface) used. One shared instance; components read it.

import { toast } from 'svelte-sonner';
import { loginUrl, sessionReasonFromClose } from './account';
import { ask } from './confirm.svelte';
import { controlAvailable as controlPanelAvailable } from './control';
import { service } from './service.svelte';
import { history } from './history.svelte';
import { pluginUi } from './plugin-ui.svelte';
import { parsePrinterTypes, type PrinterTypeInfo } from './printer-types';
import { parseDiscovered, type DiscoveredPrinter } from './discovery';
import type { HistoryMessage } from './stats';
import type { LedgerItem } from './spools';
import type { PowerMessage, Feature, FileInfo, Printer, PrinterFile, QueueJob, QuietHoursSummary, Spool, SpoolerButton } from './models';

const RECONNECT_DELAYS = [1000, 2000, 5000, 10000, 30000];

// In development the page runs on Vite's port and the API is proxied (see
// vite.config.ts). The WebSocket goes straight to Spooler: the session cookie
// is set for the host, not the port, so logging in on Spooler first is enough.
// In production it is same-origin at /ws on the page's own port (HTTP or
// HTTPS), so reverse proxies only need to pass WebSocket upgrades through.
export function wsUrl(): string {
	if (import.meta.env.DEV) return import.meta.env.VITE_SPOOLER_WS ?? 'ws://localhost:8080/ws';
	return (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws';
}

class Live {
	printers = $state<Record<string, Printer>>({});
	spools = $state<Spool[]>([]);
	queue = $state<QueueJob[]>([]);
	quietHours = $state<QuietHoursSummary | null>(null);
	// Filament deductions Spoolman hasn't taken yet (spoolman_ledger.py), and how many need a person.
	ledger = $state<LedgerItem[]>([]);
	ledgerAttention = $state(0);
	user = $state<string | null>(null);
	perms = $state<string[]>([]);
	permsKnown = $state(false);   // false until /api/me has answered
	// The advanced-control dialog: the printer it is open for.
	controlFor = $state<string | null>(null);
	// The file browser: the printer it is open for, and what the printer answered.
	// The Add printer dialog: open, and what to fill in (a device found by a scan).
	addPrinter = $state<{ ip?: string; name?: string; type?: string; scan?: boolean } | null>(null);
	scanning = $state(false);
	discovered = $state<DiscoveredPrinter[]>([]);
	filesFor = $state<string | null>(null);
	files = $state<{ list: PrinterFile[]; error: string | null; loading: boolean }>({ list: [], error: null, loading: false });
	// The print dialog: a file on the printer the browser is open for.
	printFile = $state<PrinterFile | null>(null);
	// The same dialog for a queue job that is ready on its printer ("Plate clear – start").
	printJob = $state<QueueJob | null>(null);
	fileInfo = $state<FileInfo | null>(null);
	features = $state<Record<string, Feature>>({});
	printerTypes = $state<PrinterTypeInfo[]>([]);
	buttons = $state<SpoolerButton[]>([]);
	// The button settings page listens for its Detect / Load switches / Test answers,
	// and for the server confirming a save.
	powerListeners = new Set<(msg: PowerMessage) => void>();
	savedListener: ((b: SpoolerButton) => void) | null = null;
	// printer id -> slot (as a string) -> spool id, as tray_map.json keeps it.
	trayMap = $state<Record<string, Record<string, number>>>({});
	// The spool picker: a printer, and a Canvas slot or null for the printer's one spool.
	picker = $state<{ printerId: string; trayId: number | null } | null>(null);
	buttonStates = $state<Record<string, string>>({});
	autoOffStates = $state<Record<string, string>>({});
	// Buttons whose auto-off is skipped for the running print.
	autoOffSkipped = $state<Record<string, boolean>>({});
	connected = $state(false);
	// The server's clock minus the browser's (seconds), from server_time in every
	// printer message: last_seen is server time. And a tick for "x ago" and staleness.
	clockOffset = $state(0);
	// Active forensics capture sessions (for the pill on the printer cards); only maintenance users see them.
	forensicsActive = $state<{ id: string; printer_id: string | null }[]>([]);
	// The shared "nozzle cooled down" threshold, sent with the button list.
	nozzleCooledThreshold = $state(50);
	now = $state(Date.now() / 1000);
	// A light press shows the new state at once. The printer confirms a moment later.
	lightPending = $state<Record<string, { on: boolean; until: number }>>({});
	needsLogin = $state(false);

	#ws: WebSocket | null = null;
	#attempt = 0;
	#timer: ReturnType<typeof setTimeout> | undefined;
	#scanTimer: ReturnType<typeof setTimeout> | undefined;
	#featuresTimer: ReturnType<typeof setTimeout> | undefined;
	#redirecting = false;

	// A session that ended answers 401: leave the page once, with the way back
	// and the reason, so the sign-in page can explain itself. The sign-in page
	// itself is not redirected (its /api/me check is allowed to fail).
	sessionEnded(reason = '') {
		if (typeof window === 'undefined' || /\/login\/?$/.test(window.location.pathname) || this.#redirecting) return;
		this.#redirecting = true;
		this.needsLogin = true;
		window.location.replace(loginUrl(window.location.pathname + window.location.search, reason));
	}

	// A 401 response from an API call (fetch or XHR): leave the page only when it
	// is Spooler's own session 401 (`error: "Unauthorized"`), never a proxied
	// provider's 401 such as Spoolman's. Returns true when it was a session end.
	sessionResponse(status: number, body?: unknown): boolean {
		if (status !== 401) return false;
		const data = body && typeof body === 'object' ? body as { error?: unknown; reason?: unknown } : null;
		if (!data || data.error !== 'Unauthorized') return false;
		const reason = typeof data.reason === 'string' ? data.reason : '';
		this.sessionEnded(reason);
		return true;
	}

	// Every API call in the app goes through window.fetch. Intercept 401 here
	// instead of at each call site; wrong credentials on the sign-in form are
	// not a session end and /api/login is left alone.
	installFetchGuard() {
		if (typeof window === 'undefined') return;
		const marked = window as Window & { __spoolerFetchGuarded?: boolean };
		if (marked.__spoolerFetchGuarded) return;
		marked.__spoolerFetchGuarded = true;
		const original = window.fetch.bind(window);
		window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
			const response = await original(input, init);
			if (response.status === 401) {
				const raw = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
				let path = raw;
				try {
					path = new URL(raw, window.location.origin).pathname;
				} catch {
					path = raw.split('?')[0];
				}
				if (path.startsWith('/api/') && !['/api/login', '/api/setup', '/api/auth-status'].includes(path)) {
					let body: unknown = null;
					try {
						body = await response.clone().json();
					} catch {
						// no JSON body: redirect without a note
					}
					this.sessionResponse(response.status, body);
				}
			}
			return response;
		};
	}

	start() {
		this.installFetchGuard();
		this.connect();
		this.loadUser();
		this.loadPrinterTypes();
		// Spools and the ledger wait for the features: with Spoolman off its routes answer 403.
		this.startFeatures();
		setInterval(() => (this.now = Date.now() / 1000), 5000);
		document.addEventListener('visibilitychange', () => {
			if (document.visibilityState !== 'visible') return;
			if (!this.#ws || this.#ws.readyState >= WebSocket.CLOSING) {
				this.#attempt = 0;
				this.connect();
			} else this.refresh();
		});
	}

	connect() {
		clearTimeout(this.#timer);
		const ws = new WebSocket(wsUrl());
		this.#ws = ws;
		ws.onopen = () => {
			this.connected = true;
			this.#attempt = 0;
			this.refresh();
		};
		ws.onmessage = (ev) => {
			try {
				this.handle(JSON.parse(ev.data));
			} catch (e) {
				console.error('[WS] Bad message', e);
			}
		};
		ws.onclose = (ev) => {
			this.connected = false;
			if (ev.code === 1008) {
				const reason = sessionReasonFromClose(ev.reason);
				if (reason !== null) {
					this.sessionEnded(reason);
					return;
				}
				this.needsLogin = true;
				return;
			}
			const delay = RECONNECT_DELAYS[Math.min(this.#attempt++, RECONNECT_DELAYS.length - 1)];
			this.#timer = setTimeout(() => this.connect(), delay);
		};
		ws.onerror = () => ws.close();
	}

	send(obj: object) {
		if (this.#ws?.readyState === WebSocket.OPEN) this.#ws.send(JSON.stringify(obj));
	}

	// Whatever happened while disconnected must not linger: fetch it all again.
	refresh() {
		this.send({ action: 'list_printers' });
		this.loadPrinterTypes();
		if (this.enabled('webhook_buttons')) this.send({ action: 'list_buttons' });
		this.loadSpools();
		this.loadQueue();
		this.loadLedger();
		if (history.loaded) history.load();
		this.loadService();
		pluginUi.load();
		this.loadForensics();
	}

	async loadForensics() {
		if (!this.permsKnown || !this.perms.includes('maintenance')) {
			this.forensicsActive = [];
			return;
		}
		const r = await fetch('/api/forensics').catch(() => null);
		if (!r?.ok) return;
		const d = await r.json().catch(() => ({}));
		this.forensicsActive = Array.isArray(d.active)
			? d.active.map((s: { id: string; printer_id?: string | null }) => ({ id: s.id, printer_id: s.printer_id ?? null }))
			: [];
	}

	handle(msg: { type: string; [k: string]: unknown }) {
		switch (msg.type) {
			case 'printer_update': {
				const p = msg.printer as Printer;
				if (typeof p.server_time === 'number') this.clockOffset = p.server_time - Date.now() / 1000;
				this.printers[p.id] = p;
				break;
			}
			case 'printer_removed':
				delete this.printers[msg.printer_id as string];
				break;
			case 'info':
				toast(msg.message as string);
				break;
			case 'error':
				toast.error(msg.message as string);
				break;
			case 'buttons': {
				this.buttons = (msg.buttons as SpoolerButton[]) ?? [];
				if (typeof msg.nozzle_cooled_threshold === 'number') this.nozzleCooledThreshold = msg.nozzle_cooled_threshold;
				const qh = msg.quiet_hours as Partial<QuietHoursSummary> | null | undefined;
				if (qh && typeof qh === 'object' && typeof qh.enabled === 'boolean' && typeof qh.open === 'boolean'
					&& typeof qh.queue === 'boolean' && typeof qh.start === 'string'
					&& typeof qh.end === 'string' && typeof qh.timezone === 'string') {
					this.quietHours = qh as QuietHoursSummary;
				}
				this.buttonStates = {};
				this.autoOffStates = {};
				this.autoOffSkipped = {};
				for (const b of this.buttons) {
					if (b.state) this.buttonStates[b.id] = b.state;
					if (b.auto_off_state) this.autoOffStates[b.id] = b.auto_off_state;
					if (b.auto_off_skipped) this.autoOffSkipped[b.id] = true;
				}
				break;
			}
			case 'buttons_changed':
				// No payload on purpose (permission-aware): ask for this user's view.
				if (this.enabled('webhook_buttons')) this.send({ action: 'list_buttons' });
				break;
			case 'buttons_saved': {
				const b = msg.button as SpoolerButton | undefined;
				if (!b) break;
				this.buttons = this.buttons.filter((x) => x.id !== b.id).concat([b]);
				delete this.buttonStates[b.id];
				delete this.autoOffStates[b.id];
				if (b.state) this.buttonStates[b.id] = b.state;
				if (b.auto_off_state) this.autoOffStates[b.id] = b.auto_off_state;
				this.savedListener?.(b);
				break;
			}
			case 'power_vendor':
			case 'power_targets':
			case 'power_test':
				for (const fn of this.powerListeners) fn(msg as unknown as PowerMessage);
				break;
			case 'button_result': {
				if (msg.state) this.buttonStates[msg.button_id as string] = msg.state as string;
				const label = String(msg.label || 'Button');
				if (msg.ok) {
					if (msg.state === 'on') toast(`${label}: turned on`);
					else if (msg.state === 'off') toast(`${label}: turned off`);
					else toast(`${label}: sent (HTTP ${msg.status})`);
				} else toast.error(`${label}: ${msg.error || 'failed'}`);
				break;
			}
			case 'button_state': {
				// Another browser pressed it, or the auto-off announces a pending switch-off.
				const id = msg.button_id as string;
				if (id && msg.state) this.buttonStates[id] = msg.state as string;
				if (id && 'auto_off_state' in msg) {
					if (msg.auto_off_state) this.autoOffStates[id] = msg.auto_off_state as string;
					else delete this.autoOffStates[id];
				}
				if (id && typeof msg.auto_off_skipped === 'boolean') this.autoOffSkipped[id] = msg.auto_off_skipped;
				break;
			}
			case 'features_changed':
				this.applyFeatures(msg.features as Feature[]);
				this.loadOptional();
				break;
			case 'discovery_result':
				clearTimeout(this.#scanTimer);
				this.discovered = parseDiscovered(msg.printers);
				this.scanning = false;
				break;
			case 'file_list':
				if (msg.printer_id === this.filesFor)
					this.files = { list: (msg.files as PrinterFile[]) ?? [], error: (msg.error as string) ?? null, loading: false };
				break;
			case 'file_info':
				this.fileInfo = msg as unknown as FileInfo;
				break;
			case 'tray_map':
				this.trayMap = (msg.tray_map as Record<string, Record<string, number>>) ?? {};
				this.loadSpools();
				break;
			case 'ledger_update':
				this.loadSpools();
				if (typeof msg.attention === 'number') this.ledgerAttention = msg.attention;
				this.loadLedger();
				break;
			// The queue assignment or contents changed on the server.
			case 'queue_changed':
				if (this.enabled('job_queue')) this.loadQueue();
				break;
			// A print was logged: a queued job may have finished, as the previous interface reloaded it.
			case 'history_entry':
				if (this.enabled('job_queue')) this.loadQueue();
				// The print hours grew, so a reminder may have come due.
				this.loadService();
				history.apply(msg as unknown as HistoryMessage);
				break;
			// A reference was edited, or the end-of-print picture arrived.
			case 'history_update':
			case 'history_snapshot':
				history.apply(msg as unknown as HistoryMessage);
				break;
			case 'ui_update':
				pluginUi.apply(msg);
				break;
			case 'forensics_update':
				this.loadForensics();
				break;
		}
	}

	// Printer actions: the same messages as the current frontend (ws_handler.py
	// checks the permissions, and answers with an "info" or "error").
	action(printerId: string, action: 'pause' | 'resume' | 'stop' | 'light_on' | 'light_off') {
		if (action === 'light_on' || action === 'light_off') {
			this.lightPending[printerId] = { on: action === 'light_on', until: Date.now() + 3000 };
		}
		this.send({ action, printer_id: printerId });
	}

	setSpeed(printerId: string, speed: number) {
		this.send({ action: 'set_speed', printer_id: printerId, speed });
	}

	setPower(id: string, printerId: string | null, on: boolean) {
		this.send({ action: 'set_power', button_id: id, printer_id: printerId, on });
	}

	/** Skip auto-off after the running print, or take that back (skip = false). */
	skipAutoOff(id: string, printerId: string | null, skip = true) {
		this.send({ action: 'skip_auto_off', button_id: id, printer_id: printerId, skip });
	}

	setAutoOff(id: string, autoOff: boolean) {
		this.send({ action: 'set_auto_off', button_id: id, auto_off: autoOff });
	}

	// A press on a pulsating power button cancels the pending switch-off. It does
	// not toggle the plug, which would cut the power before the nozzle has cooled.
	async runButton(id: string, printerId: string | null = null) {
		const b = this.buttons.find((x) => x.id === id);
		if (!b) return;
		if (this.autoOffStates[id]) {
			if (await ask({ title: `Cancel the automatic switch-off for "${b.label}"?`, action: 'Cancel switch-off' }))
				this.send({ action: 'cancel_auto_off', button_id: id });
			return;
		}
		if (b.confirm && !(await ask({ title: `Run "${b.label}"?`, action: 'Run' }))) return;
		this.send({ action: 'run_button', button_id: id, printer_id: printerId });
	}

	// Unknown or not yet loaded features count as on, like the current frontend,
	// so nothing flashes hidden-then-shown on first paint.
	enabled(key: string): boolean {
		return this.features[key]?.enabled ?? true;
	}

	applyFeatures(list: Feature[] = []) {
		this.features = Object.fromEntries(list.map((f) => [f.key, f]));
	}

	serverNow(): number {
		return this.now + this.clockOffset;
	}

	loadService() {
		if (this.enabled('service_log')) service.load();
	}

	// What depends on a feature switch, once the switches are known.
	loadOptional() {
		this.loadService();
		this.loadSpools();
		this.loadLedger();
	}

	// Spoolman is optional, and "not known yet" counts as off here: unlike a
	// hidden button, asking it costs a request the server refuses.
	spoolmanOn(): boolean {
		return this.features.spoolman?.enabled === true;
	}

	// The picture collection: the person's own verdict on the picture just taken.
	async markPicture(printerId: string, label: 'ok' | 'failed') {
		const r = await fetch('/api/dataset/label', {
			method: 'POST',
			headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify({ printer_id: printerId, label })
		}).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		if (!r?.ok) return toast.error(d?.error || 'Something went wrong');
		toast(label === 'ok' ? 'Saved as OK' : 'Saved as failing');
	}

	async loadFeatures() {
		clearTimeout(this.#featuresTimer);
		const r = await fetch('/api/features').catch(() => null);
		const list = r?.ok ? await r.json().catch(() => null) : null;
		if (list) return this.applyFeatures(list);
		// Much waits for the switches, so ask again until they are known. A refusal is final.
		const known = Object.keys(this.features).length > 0;
		const refused = !!r && !r.ok && r.status < 500;
		if (known || refused) return;
		clearTimeout(this.#featuresTimer);
		this.#featuresTimer = setTimeout(() => this.startFeatures(), 5000);
	}

	// The switches first, then what depends on them.
	async startFeatures() {
		await this.loadFeatures();
		this.loadOptional();
	}

	async loadPrinterTypes() {
		const r = await fetch('/api/printer-types').catch(() => null);
		if (!r?.ok) return;
		this.printerTypes = parsePrinterTypes(await r.json().catch(() => []));
	}

	// Each enabled driver plugin may offer a network scan; the server returns
	// one generic list and the Add printer dialog confirms the choice.
	discover() {
		this.discovered = [];
		this.send({ action: 'discover' });
		this.scanning = true;
		clearTimeout(this.#scanTimer);
		this.#scanTimer = setTimeout(() => (this.scanning = false), 7000);
	}

	openFiles(printerId: string) {
		this.filesFor = printerId;
		this.listFiles();
	}

	listFiles() {
		if (!this.filesFor) return;
		this.files = { list: [], error: null, loading: true };
		this.send({ action: 'list_files', printer_id: this.filesFor });
	}

	controlAvailable(p: Printer): boolean {
		return controlPanelAvailable(p, !!this.features.advanced_control?.enabled, this.perms);
	}

	lightOn(p: Printer): boolean {
		const pending = this.lightPending[p.id];
		if (pending && Date.now() < pending.until) return pending.on;
		return !!p.status?.LightStatus?.SecondLight;
	}

	// Canvas slot -> spool, over the live connection (ws_handler.py link_tray,
	// which also sets the spool's Spoolman location). Without it nothing is saved.
	linkTray(printerId: string, trayId: number, spoolId: number | null, mode: 'correct' | 'swap' = 'correct') {
		if (this.#ws?.readyState !== WebSocket.OPEN) {
			toast.error('Not connected to Spooler. Nothing was linked. Wait for the connection and try again.');
			return false;
		}
		this.send({ action: 'link_tray', printer_id: printerId, tray_id: trayId, spool_id: spoolId, mode });
		toast(spoolId != null ? `Slot ${trayId + 1} linked` : `Slot ${trayId + 1} unlinked`);
		return true;
	}

	// The one spool on a printer without a Canvas is the Spoolman spool whose
	// location is the printer's name. Clear the old one, then set the new one.
	async assignSpool(printerId: string, spoolId: number | null) {
		const p = this.printers[printerId];
		const loc = p?.name || printerId;
		const patch = (id: number, location: string) =>
			fetch(`/api/spoolman/api/v1/spool/${id}`, {
				method: 'PATCH',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ location })
			}).then((r) => {
				if (!r.ok) throw new Error(String(r.status));
			});
		try {
			const cur = this.spools.find((s) => s.location === loc || s.location === printerId);
			if (cur && cur.id !== spoolId) await patch(cur.id, '');
			if (spoolId != null) await patch(spoolId, loc);
			await this.loadSpools();
			toast(spoolId != null ? 'Spool assigned' : 'Spool unassigned');
			return true;
		} catch {
			toast.error('Failed to assign spool');
			return false;
		}
	}

	async loadSpools() {
		if (!this.spoolmanOn()) {
			this.spools = [];
			return;
		}
		const r = await fetch('/api/spoolman/api/v1/spool').catch(() => null);
		if (r?.ok) this.spools = await r.json();
	}

	async loadLedger() {
		if (!this.spoolmanOn()) {
			this.ledger = [];
			this.ledgerAttention = 0;
			return;
		}
		const r = await fetch('/api/spoolman-ledger').catch(() => null);
		if (!r?.ok) return;
		const d = await r.json();
		this.ledger = d.items ?? [];
		this.ledgerAttention = d.summary?.attention ?? 0;
	}

	async loadQueue() {
		const r = await fetch('/api/queue').catch(() => null);
		if (r?.ok) {
			const d = await r.json();
			this.queue = d.jobs ?? [];
			this.quietHours = d.quiet_hours ?? null;
		}
	}

	async loadUser() {
		const r = await fetch('/api/me').catch(() => null);
		if (r?.ok) {
			const me = await r.json();
			this.user = me.user ?? null;
			this.perms = (me.permissions ?? []).map((x: { key: string } | string) => (typeof x === 'string' ? x : x.key));
			this.permsKnown = true;
			await this.loadForensics();
		}
		else if (r?.status === 401) this.needsLogin = true;
	}
}

export const live = new Live();
if (typeof window !== 'undefined') live.installFetchGuard();
