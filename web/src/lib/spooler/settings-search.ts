// Client-side search over the settings sections a person may open. Matches
// section names, descriptions, plain-word keywords and live feature text.
import type { SettingsGroup, SettingsItem } from './settings-sections';

export type SearchFeature = { name?: string | null; description?: string | null };
export type SettingsMatch = { item: SettingsItem; group: SettingsGroup; context: string };

const norm = (text: string) => text.toLowerCase().replace(/_/g, ' ').replace(/\s+/g, ' ').trim();
const shorten = (text: string, max = 140) => {
	if (text.length <= max) return text;
	const cut = text.slice(0, max);
	return cut.slice(0, cut.lastIndexOf(' ') > max * 0.6 ? cut.lastIndexOf(' ') : max).trimEnd() + '…';
};

export function searchSettings(
	groups: SettingsGroup[],
	query: string,
	features: Record<string, SearchFeature> = {}
): SettingsMatch[] {
	const q = norm(query);
	if (!q) return [];
	const terms = q.split(' ');
	const scored: (SettingsMatch & { score: number; order: number })[] = [];
	let order = 0;
	for (const group of groups) {
		const groupTitle = norm(group.title);
		for (const item of group.items) {
			const label = norm(item.label);
			const description = norm(item.description);
			const keywords = (item.keywords ?? []).map(norm);
			const featureParts = (item.searchFeatures ?? []).flatMap((key) => {
				const f = features[key];
				return f ? [{ key: norm(key), name: norm(f.name ?? ''), description: norm(f.description ?? ''), rawDescription: (f.description ?? '').trim() }] : [];
			});
			const featureText = norm(featureParts.map((f) => `${f.key} ${f.name} ${f.description}`).join(' '));
			const haystack = [label, description, groupTitle, ...keywords, featureText].join(' ');
			if (!terms.every((term) => haystack.includes(term))) continue;
			let score = 10;
			if (label === q) score = 100;
			else if (label.startsWith(q)) score = 80;
			else if (label.includes(q)) score = 60;
			else if (terms.length > 1 && terms.every((term) => label.includes(term))) score = 55;
			else if (keywords.some((k) => k === q)) score = 55;
			else if (keywords.some((k) => k.includes(q))) score = 40;
			else if (description.includes(q)) score = 35;
			else if (featureText.includes(q)) score = 30;
			const matchedFeature = featureParts.find((f) => terms.some((term) => `${f.key} ${f.name} ${f.description}`.includes(term)));
			const context = matchedFeature?.rawDescription && !terms.some((term) => description.includes(term))
				? matchedFeature.rawDescription : item.description;
			scored.push({ item, group, context: shorten(context), score, order: order++ });
		}
	}
	scored.sort((a, b) => b.score - a.score || a.order - b.order);
	return scored.map(({ score, order: _order, ...match }) => match);
}
