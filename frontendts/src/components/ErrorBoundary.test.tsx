import { afterEach, expect, it, vi } from 'vitest';
import { ErrorBoundary } from '@/components/ErrorBoundary';
import { byButton, byText, findText, mount, unmountAll } from '@/test/dom';

vi.mock('@/lib/browserErrors', () => ({ reportBrowserError: vi.fn() }));
afterEach(unmountAll);

it('says in plain words that a page broke, never the error itself, and lets a reader leave it', async () => {
  vi.spyOn(console, 'error').mockImplementation(() => undefined);
  const Broken = () => {
    throw new TypeError("Cannot read properties of undefined (reading 'color')");
  };
  mount(
    <ErrorBoundary>
      <Broken />
    </ErrorBoundary>,
  );
  await findText('This page stopped working');
  expect(byText(/Cannot read properties/)).toBeNull();
  expect(byButton('Load it again')).not.toBeNull();
  expect(document.querySelector('a[href="/"]')?.textContent).toBe('All your maps'); // it may break each time it loads
  vi.restoreAllMocks();
});
