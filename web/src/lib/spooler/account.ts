import { resolve } from '$app/paths';

// Signing in and out. The sign-in page is /login; the server sends a
// signed-out browser there with ?next= the page it asked for.

const HOME = '/';

/** Where to go after signing in: the page in ?next=, if it is a page on this
 *  site, else the start page. Never another site, the API, or /login again. */
export function safeNext(next: string | null | undefined): string {
	if (!next || !next.startsWith('/') || next.startsWith('//') || next.includes('\\')) return HOME;
	let url: URL;
	try {
		url = new URL(next, 'http://spooler.invalid');
	} catch {
		return HOME;
	}
	if (url.origin !== 'http://spooler.invalid') return HOME;
	const path = url.pathname.replace(/\/$/, '');
	if (path === '/login' || path === '/api' || path.startsWith('/api/')) return HOME;
	if (next.split('?')[0] !== url.pathname) return HOME; // it had ../ or the like: don't guess
	return url.pathname + url.search;
}

// Why a session ended, as the server sends it on a 401, a WebSocket close or
// the page redirect. The sign-in page turns these into one short note; an
// unknown code stays silent rather than guessing.
const SESSION_REASON_TEXT: Record<string, string> = {
	session_expired: 'Your session expired. Sign in again to continue.',
	session_invalid: 'Your session is no longer valid. Spooler may have restarted; sign in again.',
	signed_out: 'You signed out. Sign in again to continue.',
	signed_out_elsewhere: 'You were signed out somewhere else. Sign in again to continue.',
	password_changed: 'Your password was changed. Sign in again to continue.',
	account_removed: 'Your account was removed. Sign in again.'
};

export function sessionReasonText(reason: string | null | undefined): string {
	return reason && Object.hasOwn(SESSION_REASON_TEXT, reason) ? SESSION_REASON_TEXT[reason] : '';
}

/** The sign-in address for returning to `next` after signing in, with a known reason note. */
export function loginUrl(next: string | null | undefined, reason?: string | null): string {
	let url = `${resolve('/login')}?next=${encodeURIComponent(safeNext(next))}`;
	if (reason && Object.hasOwn(SESSION_REASON_TEXT, reason)) {
		url += `&reason=${encodeURIComponent(reason)}`;
	}
	return url;
}

/** The reason in a 1008 Unauthorized WebSocket close, "" when unknown, or null for other closes. */
export function sessionReasonFromClose(reason: string): string | null {
	const match = /^Unauthorized(?:: (.+))?$/.exec(reason || '');
	if (!match) return null;
	const code = match[1] || '';
	return code && Object.hasOwn(SESSION_REASON_TEXT, code) ? code : '';
}

export async function signOut() {
	await fetch('/api/logout', { method: 'POST' }).catch(() => {});
	location.replace(resolve('/login'));
}
