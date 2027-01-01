import { expect, it, vi } from 'vitest';
import { findText } from '@/test/dom';

vi.mock('@mundi/ee', () => ({ init: () => Promise.reject(new Error('no session provider')) }));
vi.mock('@/App', () => ({ default: () => null }));
vi.mock('@/lib/analytics', () => ({ initAnalytics: vi.fn(), trackError: vi.fn() }));
vi.mock('@/lib/browserErrors', () => ({ reportBrowserError: vi.fn(), watchBrowserErrors: vi.fn() }));

it('a page that cannot start says what to do, in no words of its makers', async () => {
  vi.spyOn(console, 'error').mockImplementation(() => undefined);
  document.body.innerHTML = '<div id="root"></div>';
  await import('@/main');
  await findText('Ingabe did not open', 'h1');
  expect(document.body.textContent).toBe('Ingabe did not openRefresh the page to try again.');
});
