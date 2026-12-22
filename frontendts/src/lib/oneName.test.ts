import { expect, it } from 'vitest';

const files = import.meta.glob<string>('../**/*.{ts,tsx}', { query: '?raw', import: 'default', eager: true });

// Ingabe has one helper, Sage: whoever uses it is never told the name of the model behind it (Roger, 2026-12-22). The privacy
// policy is the exception: it has to say which company the data goes to. The server's words: src/test_one_name.py.
it('never says the name of the model behind Sage', () => {
  const screens = Object.entries(files).filter(([path]) => !path.includes('.test.') && !path.endsWith('/PrivacyPolicy.tsx'));
  expect(screens.length).toBeGreaterThan(100);
  expect(screens.filter(([, text]) => /\b(Claude|Anthropic)\b/.test(text)).map(([path]) => path)).toEqual([]);
});
