import { redirect } from '@sveltejs/kit';

// The account page now owns the password form; keep old links working.
export const load = () => {
	redirect(307, '/settings/account');
};
