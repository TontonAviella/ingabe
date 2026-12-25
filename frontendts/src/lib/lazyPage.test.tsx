import { Suspense } from 'react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { ErrorBoundary } from '@/components/ErrorBoundary';
import { mount, unmountAll } from '@/test/dom';

vi.mock('@/lib/browserErrors', () => ({ reportBrowserError: vi.fn() }));

const reload = vi.fn();
const gone = () => Promise.reject(new TypeError('Failed to fetch dynamically imported module'));
const settled = () => new Promise((done) => setTimeout(done, 20));

/** The module fresh, as after each load of the page: what it remembers is gone, what the tab remembers stays. */
async function openPage(load: () => Promise<{ default: () => React.ReactNode }>) {
  vi.resetModules();
  const { lazyPage, watchMissingFiles } = await import('@/lib/lazyPage');
  watchMissingFiles();
  const Page = lazyPage(load);
  mount(
    <ErrorBoundary>
      <Suspense fallback={<p>Loading</p>}>
        <Page />
      </Suspense>
    </ErrorBoundary>,
  );
  await settled();
}

beforeEach(() => {
  sessionStorage.clear();
  reload.mockClear();
  vi.stubGlobal('location', { ...window.location, reload });
  vi.spyOn(console, 'error').mockImplementation(() => undefined);
});
afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it('shows a page whose file is there', async () => {
  await openPage(() => Promise.resolve({ default: () => <p>Your maps</p> }));
  expect(document.body.textContent).toContain('Your maps');
  expect(reload).not.toHaveBeenCalled();
});

it('loads the page again when a release took its file away, and waits instead of breaking', async () => {
  await openPage(gone);
  expect(reload).toHaveBeenCalledTimes(1);
  expect(document.body.textContent).toContain('Loading');
  expect(document.body.textContent).not.toContain('stopped working');
});

it('says so when the file is still missing after that, and does not load again and again', async () => {
  await openPage(gone);
  unmountAll();
  await openPage(gone);
  await vi.waitFor(() => expect(document.body.textContent).toContain('stopped working')); // on a busy machine later than `settled`
  expect(reload).toHaveBeenCalledTimes(1);
});

it('leaves the event alone, so nobody is handed nothing in place of a file', async () => {
  await openPage(() => Promise.resolve({ default: () => <p>Your maps</p> }));
  const event = new Event('vite:preloadError', { cancelable: true });
  window.dispatchEvent(event);
  expect(event.defaultPrevented).toBe(false);
  expect(reload).toHaveBeenCalledTimes(1);
});
