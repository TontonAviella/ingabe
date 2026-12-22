import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { ErrorBoundary } from '@/components/ErrorBoundary';
import { MapDrawer, MapDrawerProvider, ToolSlot, useMapDrawer } from '@/components/MapDrawer';
import { byButton, byText, click, findText, mount, unmountAll } from '@/test/dom';

vi.mock('@/lib/browserErrors', () => ({ reportBrowserError: vi.fn() }));
beforeEach(() => {
  vi.spyOn(console, 'error').mockImplementation(() => undefined);
});
afterEach(() => {
  unmountAll();
  vi.restoreAllMocks();
});

const Broken = () => {
  throw new TypeError("Cannot read properties of undefined (reading 'color')");
};

it('says in plain words that a page broke, never the error itself, and lets a reader leave it', async () => {
  mount(
    <ErrorBoundary>
      <Broken />
    </ErrorBoundary>,
  );
  await findText('This page stopped working');
  expect(byText(/Cannot read properties/)).toBeNull();
  expect(byButton('Load it again')).not.toBeNull();
  expect(document.querySelector('a[href="/"]')?.textContent).toBe('All your maps'); // it may break each time it loads
});

// Until 2026-12-22 one list that could not be drawn took the whole map away.
it('keeps the map and the other tools when one tool breaks', async () => {
  function FarmMap() {
    const drawer = useMapDrawer();
    return (
      <MapDrawerProvider drawer={drawer}>
        <MapDrawer drawer={drawer} />
        <p>the map</p>
        <ToolSlot tool="fields">
          <Broken />
        </ToolSlot>
        <ToolSlot tool="layers">
          <p>the layers</p>
        </ToolSlot>
      </MapDrawerProvider>
    );
  }
  mount(
    <MemoryRouter>
      <FarmMap />
    </MemoryRouter>,
  );
  const fields = await findText('Fields stopped working');
  expect(fields.closest('[data-tool]')?.getAttribute('data-tool')).toBe('fields');
  expect(byText('This page stopped working')).toBeNull();
  expect(byText('the map')).not.toBeNull();
  click(document.querySelector('[data-tab="layers"]') as Element);
  await vi.waitFor(() => expect(byText('the layers')?.closest('[data-tool]')?.classList).not.toContain('hidden'));
});
