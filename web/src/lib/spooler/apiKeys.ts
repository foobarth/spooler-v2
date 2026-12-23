// Settings -> API access key helpers (#185).
import type { ApiKeyInfo } from './api-types';
export type ApiKey = ApiKeyInfo;

/** After rotating `oldId`, put the old record (now expiring) in its place and append the replacement. */
export function rotatedTokens(tokens: ApiKey[], oldId: string, previous: ApiKey, replacement: ApiKey): ApiKey[] {
	return [...tokens.map((t) => (t.id === oldId ? previous : t)), replacement];
}

/** A key already in its 24-hour overlap cannot be rotated again. */
export function canRotate(token: Pick<ApiKey, 'expires_at'>): boolean {
	return !token.expires_at;
}
