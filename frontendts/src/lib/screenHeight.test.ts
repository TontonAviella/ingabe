// On an Android phone 100vh (h-screen) is the screen without the browser's bar, so a page that high is taller than what is seen: it
// scrolls, and the map's name goes under the address bar (Roger's phone, 2026-12-27). A page takes dvh or svh instead.
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { expect, it } from 'vitest';

const SRC = join(__dirname, '..');

it('no page on a phone is as high as the screen without the bar', () => {
  const tall = readdirSync(SRC, { recursive: true, encoding: 'utf8' })
    .filter((file) => /\.(tsx?|css)$/.test(file) && !file.includes('.test.'))
    .flatMap((file) =>
      readFileSync(join(SRC, file), 'utf8')
        .split('\n')
        .filter(
          (line) =>
            /\b\d+vh\b/.test(line.replace(/\b[1-9]\dvh\b/g, '')) ||
            /(?<!lg:)\b(?:min-|max-)?h-screen\b/.test(line.replace(/lg:h-screen/g, '')),
        )
        .map((line) => `${file}: ${line.trim().slice(0, 80)}`),
    );
  expect(tall).toEqual([]);
});
