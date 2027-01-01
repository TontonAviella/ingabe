import { apiFetch } from '@mundi/ee';
import { afterEach, expect, it, vi } from 'vitest';
import AttributeTable from '@/components/AttributeTable';
import type { MapLayer } from '@/lib/types';
import { byText, click, findButton, findText, mount, unmountAll } from '@/test/dom';

vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));
const fetchMock = vi.mocked(apiFetch);
afterEach(() => {
  unmountAll();
  fetchMock.mockReset();
});

const layer: MapLayer = { id: 'Lplots00001', name: 'Plots', type: 'vector', feature_count: 40 };
const page = (rows: number, total_count: number | null) =>
  Response.json({
    data: Array.from({ length: rows }, (_, i) => ({ id: String(i + 1), attributes: { crop: 'maize' } })),
    offset: 0,
    limit: 100,
    has_more: rows === 100,
    total_count,
    field_names: ['crop'],
  });
const open = (over: Partial<MapLayer> = {}) => mount(<AttributeTable layer={{ ...layer, ...over }} isOpen onClose={vi.fn()} />);
const title = async () => (await findText(/^Attributes: Plots/, 'h2')).textContent;

it('a table the server refuses is asked for once, and the person is told', async () => {
  fetchMock.mockImplementation(async () => Response.json({ detail: 'x' }, { status: 403 }));
  open();
  await findText(/^The table could not be opened\./);
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it('an empty table says so, and not the number of shapes the layer once had', async () => {
  fetchMock.mockImplementation(async () => page(0, 0));
  open();
  await findText('No rows');
  expect(await title()).toBe('Attributes: Plots(0 features)');
  expect(byText('1 field • Page 1')).not.toBeNull();
});

it('a table nobody counted says which rows are shown, and no total', async () => {
  fetchMock.mockImplementation(async () => page(100, null));
  open({ feature_count: undefined });
  await findText('Showing 1-100');
  expect(await title()).toBe('Attributes: Plots');
  click(await findButton('Next'));
  await vi.waitFor(() => expect(fetchMock).toHaveBeenLastCalledWith('/api/layer/Lplots00001/attributes?offset=100&limit=100'));
});
