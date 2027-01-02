import { describe, expect, it } from 'vitest';

const files = import.meta.glob<string>(['/src/**/*.{ts,tsx}', '!/src/**/*.test.*'], { query: '?raw', import: 'default', eager: true });

describe('what a finger touches', () => {
  it('is made smaller for a mouse, never for a wide screen', () => {
    // Until 2027-01-02 buttons went from 44 to 36 px at 640 px of width: so they were on a tablet and on a phone held sideways,
    // which are wider than that and are touched with a finger.
    const byWidth = Object.entries(files).flatMap(([file, text]) =>
      (text.match(/(?<![\w-])(sm|md|lg|xl|max-sm|max-lg):(min-h|min-w|size)-(\d|1[01])(?![\d.])/g) ?? []).map((name) => `${file} ${name}`),
    );
    expect(byWidth).toEqual([]);
  });
});
