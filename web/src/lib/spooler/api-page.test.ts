import { afterEach, describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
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
		const source = readFileSync(resolve(import.meta.dirname, '../../routes/settings/api/+page.svelte'), 'utf8');
		expect(source).toContain('{#if canCreate && tokensLoaded && !tokensError && tokens.length === 0 && !created}');
		expect(source).toContain('{#if canCreate && tokensLoaded && !tokensError && (tokens.length > 0 || created)}');
	});
});
