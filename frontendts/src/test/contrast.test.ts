import { readFileSync } from 'node:fs';
import { expect, it } from 'vitest';

/** What is written can be read, in the sun as well: every colour for words against every surface words stand on (WCAG 2.1 AA: 4.5 to 1). */
const colour = (name: string) => new RegExp(`--color-${name}: (#[0-9a-f]{6})`).exec(readFileSync('src/index.css', 'utf8'))?.[1] ?? name;
const light = (hex: string) =>
  [1, 3, 5]
    .map((at) => Number.parseInt(hex.slice(at, at + 2), 16) / 255)
    .map((part) => (part <= 0.04045 ? part / 12.92 : ((part + 0.055) / 1.055) ** 2.4))
    .reduce((sum, part, i) => sum + part * [0.2126, 0.7152, 0.0722][i], 0);
const contrast = (a: string, b: string) => {
  const [less, more] = [light(colour(a)), light(colour(b))].sort((x, y) => x - y);
  return (more + 0.05) / (less + 0.05);
};

const WORDS = ['fg', 'fg-soft', 'fg-muted', 'fg-subtle', 'caramel', 'caramel-hi', 'parcel', 'kivu', 'ok', 'warn', 'bad'];

it.each(WORDS.flatMap((words) => ['canvas', 'panel', 'raised'].map((surface) => [words, surface] as const)))(
  'words in %s can be read on %s',
  (words, surface) => {
    expect(contrast(words, surface)).toBeGreaterThanOrEqual(4.5);
  },
);

it('knows black from white, and the words of a button from its colour', () => {
  expect(contrast('#000000', '#ffffff')).toBeCloseTo(21, 5);
  expect(contrast('panel', 'caramel')).toBeGreaterThanOrEqual(4.5);
});
