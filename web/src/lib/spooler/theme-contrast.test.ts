import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

// docs/design.md: text has at least 4.5:1 contrast against its background, in both modes.
const css = readFileSync(resolve(import.meta.dirname, '../../routes/layout.css'), 'utf8');

type Rgb = [number, number, number];

function token(mode: ':root' | '.dark', name: string): Rgb {
	const block = css.slice(css.indexOf(`${mode} {`)).split('\n}')[0];
	const found = block.match(new RegExp(`--${name}: oklch\\(([\\d.]+) ([\\d.]+) ([\\d.]+)\\)`));
	if (!found) throw new Error(`no opaque --${name} in ${mode}`);
	return oklchToLinear(Number(found[1]), Number(found[2]), Number(found[3]));
}

function oklchToLinear(L: number, C: number, hue: number): Rgb {
	const a = C * Math.cos((hue * Math.PI) / 180);
	const b = C * Math.sin((hue * Math.PI) / 180);
	const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3;
	const m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3;
	const s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3;
	const clip = (v: number) => Math.min(1, Math.max(0, v));
	return [
		clip(4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s),
		clip(-1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s),
		clip(-0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s)
	];
}

const luminance = ([r, g, b]: Rgb) => 0.2126 * r + 0.7152 * g + 0.0722 * b;

function contrast(x: Rgb, y: Rgb): number {
	const [hi, lo] = [luminance(x), luminance(y)].sort((p, q) => q - p);
	return (hi + 0.05) / (lo + 0.05);
}

describe('theme contrast', () => {
	it('measures black on white as 21:1', () => {
		expect(contrast(oklchToLinear(1, 0, 0), oklchToLinear(0, 0, 0))).toBeCloseTo(21, 0);
	});

	it.each([':root', '.dark'] as const)('text on the orange main button is readable in %s', (mode) => {
		expect(contrast(token(mode, 'primary-foreground'), token(mode, 'primary'))).toBeGreaterThanOrEqual(4.5);
	});
});
