import { describe, expect, it } from 'vitest';
import { loginUrl, safeNext, sessionReasonFromClose, sessionReasonText } from './account';

describe('where sign-in sends you after', () => {
	it('back to the page you were going to', () => {
		expect(safeNext('/queue')).toBe('/queue');
		expect(safeNext('/settings/users?x=1')).toBe('/settings/users?x=1');
		expect(safeNext('/old/')).toBe('/old/');
	});

	it('to the start page when there is nowhere to go back to', () => {
		expect(safeNext(null)).toBe('/');
		expect(safeNext('')).toBe('/');
	});

	it('never to another site, the API, or the sign-in page again', () => {
		for (const bad of ['https://evil.example/', '//evil.example/', '/\\evil.example', 'javascript:alert(1)',
			'/login', '/login/', '/api/me', '/queue/../api/me'])
			expect(safeNext(bad)).toBe('/');
	});
});


describe('why a session ended', () => {
	it('turns known reasons into a short note and leaves unknown ones silent', () => {
		expect(sessionReasonText('session_expired')).toContain('session expired');
		expect(sessionReasonText('session_invalid')).toContain('Spooler may have restarted');
		expect(sessionReasonText('signed_out_elsewhere')).toContain('signed out somewhere else');
		expect(sessionReasonText('password_changed')).toContain('password was changed');
		expect(sessionReasonText('account_removed')).toContain('account was removed');
		expect(sessionReasonText('')).toBe('');
		expect(sessionReasonText('made_up')).toBe('');
		expect(sessionReasonText(null)).toBe('');
	});

	it('builds a sign-in URL with the safe next page and only a known reason', () => {
		expect(loginUrl('/queue?view=list', 'session_expired')).toBe(
			'/login?next=%2Fqueue%3Fview%3Dlist&reason=session_expired'
		);
		expect(loginUrl('/login', 'password_changed')).toBe('/login?next=%2F&reason=password_changed');
		expect(loginUrl('/queue', 'made_up')).toBe('/login?next=%2Fqueue');
	});

	it('reads the reason out of a WebSocket 1008 close, ignoring other closes', () => {
		expect(sessionReasonFromClose('Unauthorized: password_changed')).toBe('password_changed');
		expect(sessionReasonFromClose('Unauthorized: session_expired')).toBe('session_expired');
		expect(sessionReasonFromClose('Unauthorized')).toBe('');
		expect(sessionReasonFromClose('Unauthorized: something_new')).toBe('');
		expect(sessionReasonFromClose('Origin not allowed')).toBeNull();
		expect(sessionReasonFromClose('')).toBeNull();
	});
});
