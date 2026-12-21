// First-run setup checklist (#376): the admin's "Set up Spooler" card on the dashboard.
// Whether a step is done comes from the server (what is configured), never from clicks here.

export type StepKey = 'printer' | 'spoolman' | 'notifications' | 'users';
export type OnboardingStatus = { show: boolean; steps: Record<StepKey, boolean> };

const KEYS: StepKey[] = ['printer', 'spoolman', 'notifications', 'users'];

export type ChecklistItem = { key: StepKey; done: boolean; optional: boolean };
export type Checklist = { items: ChecklistItem[]; done: number; total: number; allDone: boolean; firstOpen: StepKey | null };

/** The card's items in order: the printer, then the optional basics. */
export function checklist(status: OnboardingStatus): Checklist {
	const items = KEYS.map((key) => ({ key, done: status.steps[key], optional: key !== 'printer' }));
	const done = items.filter((i) => i.done).length;
	return {
		items,
		done,
		total: items.length,
		allDone: done === items.length,
		firstOpen: items.find((i) => !i.done)?.key ?? null
	};
}

/** The server's answer, or a hidden card when it cannot be read. */
export function parseStatus(data: unknown): OnboardingStatus {
	const d = (data ?? {}) as { show?: unknown; steps?: Record<string, unknown> };
	const steps = Object.fromEntries(KEYS.map((k) => [k, d.steps?.[k] === true])) as Record<StepKey, boolean>;
	return { show: d.show === true, steps };
}

export async function loadOnboarding(): Promise<OnboardingStatus> {
	const r = await fetch('/api/onboarding').catch(() => null);
	return parseStatus(r?.ok ? await r.json().catch(() => null) : null);
}

/** Finish or dismiss the checklist (true), or bring it back (false). Throws with the server's message. */
export async function setOnboardingDone(done: boolean): Promise<OnboardingStatus> {
	const r = await fetch('/api/onboarding', {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ done })
	}).catch(() => null);
	const d = await r?.json().catch(() => null);
	if (!r?.ok) throw new Error(d?.error || 'Could not save the setup checklist');
	return parseStatus(d);
}
