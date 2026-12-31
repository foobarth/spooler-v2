import { afterEach, describe, expect, it, vi } from 'vitest';
import { live } from './live.svelte';

afterEach(() => vi.unstubAllGlobals());

describe('leaving a page when the session ends', () => {
	it('stays on the sign-in page and redirects other pages once with next and reason', () => {
		const replace = vi.fn();
		const location = { pathname: '/login', search: '', origin: 'http://spooler.test', replace };
		vi.stubGlobal('window', { location });

		live.sessionEnded('session_expired');
		expect(replace).not.toHaveBeenCalled();

		location.pathname = '/queue';
		location.search = '?view=list';
		live.sessionEnded('password_changed');
		expect(replace).toHaveBeenCalledTimes(1);
		expect(replace).toHaveBeenCalledWith('/login?next=%2Fqueue%3Fview%3Dlist&reason=password_changed');

		replace.mockClear();
		live.sessionEnded('session_expired');
		expect(replace).not.toHaveBeenCalled();
	});

	it('sends a 401 response body through the same session end, and ignores other statuses', () => {
		const spy = vi.spyOn(live, 'sessionEnded').mockImplementation(() => {});
		try {
			expect(live.sessionResponse(401, { error: 'Unauthorized', reason: 'password_changed' })).toBe(true);
			expect(spy).toHaveBeenCalledWith('password_changed');
			spy.mockClear();
			expect(live.sessionResponse(401, null)).toBe(true);
			expect(spy).toHaveBeenCalledWith('');
			spy.mockClear();
			expect(live.sessionResponse(200, { reason: 'password_changed' })).toBe(false);
			expect(spy).not.toHaveBeenCalled();
		} finally {
			spy.mockRestore();
		}
	});
});
