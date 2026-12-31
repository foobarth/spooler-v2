import { afterEach, describe, expect, it } from 'vitest';
import { render } from 'svelte/server';
import ApiPage from '../../routes/settings/api/+page.svelte';
import { live } from './live.svelte';

afterEach(() => {
	live.perms = [];
	live.user = null;
});

describe('API access page', () => {
	it('shows the create form only to people who may create keys', () => {
		live.perms = ['view'];
		live.user = 'viewer';
		expect(render(ApiPage).body).not.toContain('Create a key');
		live.perms = ['view', 'apitokens.manage'];
		live.user = 'admin';
		expect(render(ApiPage).body).toContain('Create a key');
	});
});
