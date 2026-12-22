// Which pages the phone's tab bar shows, and what its "More" holds.

type Entry = { tab?: boolean; count?: number; active: boolean };

const PLACES = 4;

/** The pages marked as tabs, in menu order; a place left empty by a feature that is
 *  off goes to the next page. "More" carries the counts and the active mark of the rest. */
export function splitTabs<T extends Entry>(items: T[]): { tabs: T[]; more: { items: T[]; count: number; active: boolean } } {
	const spare = items.filter((x) => !x.tab).slice(0, Math.max(0, PLACES - items.filter((x) => x.tab).length));
	const tabs = items.filter((x) => x.tab || spare.includes(x)).slice(0, PLACES);
	const rest = items.filter((x) => !tabs.includes(x));
	return { tabs, more: { items: rest, count: rest.reduce((n, x) => n + (x.count ?? 0), 0), active: rest.some((x) => x.active) } };
}
