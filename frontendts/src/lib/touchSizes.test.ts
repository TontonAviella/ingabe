import { describe, expect, it } from 'vitest';

const files = import.meta.glob<string>(['/src/**/*.{ts,tsx}', '!/src/**/*.test.*'], { query: '?raw', import: 'default', eager: true });

/** Each <button …> and <a …> of a file up to the end of its opening tag, with braces and quotes in it as they stand. */
function pressed(text: string): string[] {
  const tags: string[] = [];
  for (const { index } of text.matchAll(/<(?:button|a)\s/g)) {
    let [depth, at] = [0, index];
    for (; at < text.length; at++) {
      if (text[at] === '{') depth += 1;
      else if (text[at] === '}') depth -= 1;
      else if (text[at] === '>' && depth === 0 && text[at - 1] !== '=') break;
    }
    tags.push(text.slice(index, at));
  }
  return tags;
}

describe('what a finger touches', () => {
  it('is made smaller for a mouse, never for a wide screen', () => {
    // Until 2027-01-02 buttons went from 44 to 36 px at 640 px of width: so they were on a tablet and on a phone held sideways,
    // which are wider than that and are touched with a finger.
    const byWidth = Object.entries(files).flatMap(([file, text]) =>
      (text.match(/(?<![\w-])(sm|md|lg|xl|max-sm|max-lg):(min-h|min-w|size)-(\d|1[01])(?![\d.])/g) ?? []).map((name) => `${file} ${name}`),
    );
    expect(byWidth).toEqual([]);
  });

  it('is 44 px from the start, unless more than is drawn answers to the finger', () => {
    const small = Object.entries(files).flatMap(([file, text]) =>
      pressed(text)
        .filter((tag) => /(?<![\w:-])(min-h|size|h)-([5-9]|10)(?![\d.\w-])/.test(tag) && !/after:-inset|after:absolute/.test(tag))
        // the placing of before the one drawer (?drawer=0), which nobody is led to, and what only a wide window with a mouse shows
        .filter((tag) => !/oneDrawer|\bhidden (size|h)-|xl:hidden|sm:hidden|mobileWorkspacePanel|setPanelsHidden/.test(tag))
        .map((tag) => `${file} ${/aria-label=["{`]+([^"}`]+)/.exec(tag)?.[1] ?? tag.replace(/\s+/g, ' ').slice(0, 160)}`),
    );
    expect(small).toEqual([]);
  });
});
