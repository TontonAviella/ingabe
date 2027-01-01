import { apiFetch } from '@mundi/ee';
import type { Map as MLMap } from 'maplibre-gl';
import { toast } from 'sonner';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { CLICK_FILL, injectOverridesIntoStyle, type PaintOverrides, useLayerPaintOverrides } from '@/hooks/useLayerPaintOverrides';
import { click, findButton, findText, mount, unmountAll } from '@/test/dom';

vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));
vi.mock('sonner', () => ({ toast: { error: vi.fn() } }));

const LINES = 'Lcontours001';
const style = () => ({
  layers: [
    { id: `${LINES}${CLICK_FILL}`, type: 'fill', source: LINES, paint: { 'fill-opacity': 0 } },
    { id: `${LINES}-line`, type: 'line', source: LINES, paint: {} as Record<string, unknown> },
    { id: 'photo', type: 'raster', source: `cog-source-${LINES}`, paint: {} as Record<string, unknown> },
  ],
});
const painted = vi.fn();
const map = { getStyle: style, setPaintProperty: painted, on: vi.fn(), off: vi.fn() } as unknown as MLMap;

let kept: () => Response;
let save: () => Response;
beforeEach(() => {
  kept = () => Response.json({});
  save = () => Response.json({ ok: true });
  vi.mocked(apiFetch).mockImplementation(async (_, init) => (init?.method === 'PATCH' ? save() : kept()));
});
afterEach(() => {
  unmountAll();
  vi.clearAllMocks();
});

function Layers({ ready = true }: { ready?: boolean }) {
  const { overrides, setLayerOpacity, setLayerColor } = useLayerPaintOverrides({ map, mapId: 'M1', isMapReady: ready });
  return (
    <>
      <p>{JSON.stringify(overrides)}</p>
      <button type="button" onClick={() => setLayerOpacity(LINES, 0.5)}>
        Half
      </button>
      <button type="button" onClick={() => setLayerColor(LINES, '#00ff00')}>
        Green
      </button>
    </>
  );
}

it('a layer drawn as lines made weaker stays lines: the unseen fill that takes the taps is not painted', async () => {
  mount(<Layers />);
  click(await findButton('Half'));
  expect(painted.mock.calls).toEqual([
    [`${LINES}-line`, 'line-opacity', 0.5],
    ['photo', 'raster-opacity', 0.5],
  ]);
  const next = style();
  injectOverridesIntoStyle(next, { [LINES]: { opacity: 0.5, color: '#00ff00' } });
  expect(next.layers.map((l) => l.paint)).toEqual([
    { 'fill-opacity': 0 },
    { 'line-opacity': 0.5, 'line-color': '#00ff00' },
    { 'raster-opacity': 0.5 },
  ]);
});

it('the strength and colour chosen before are read once when the map is ready, and a choice made meanwhile stays', async () => {
  const before: PaintOverrides = { [LINES]: { opacity: 0.2 }, Lfields00001: { opacity: 0.4, color: '#aabbcc' } };
  let answer: (kept: Response) => void = () => undefined;
  vi.mocked(apiFetch).mockImplementation((_, init) =>
    init?.method === 'PATCH' ? Promise.resolve(save()) : new Promise<Response>((done) => (answer = done)),
  );
  mount(<Layers />);
  click(await findButton('Half'));
  answer(Response.json(before));
  await findText(JSON.stringify({ ...before, [LINES]: { opacity: 0.5 } }));
  expect(vi.mocked(apiFetch).mock.calls.filter(([, init]) => !init?.method)).toEqual([['/api/maps/M1/layer-overrides']]);
});

it('a look that could not be kept is said, in one line however often', async () => {
  save = () => Response.json({ detail: 'x' }, { status: 403 });
  mount(<Layers />);
  click(await findButton('Half'));
  click(await findButton('Green'));
  const line = ["Couldn't save how this layer looks. Try again.", { id: 'layer-look' }];
  await vi.waitFor(() => expect(vi.mocked(toast.error).mock.calls).toEqual([line, line]));
});
