import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import { MapDrawer, MapDrawerProvider, ToolSlot, useMapDrawer } from '@/components/MapDrawer';
import { useHiddenLayers } from '@/hooks/useHiddenLayers';
import { useKeptSwitch } from '@/hooks/useKeptSwitch';
import { isPlace, landLayer } from '@/lib/landMaps';
import type { MapLayer } from '@/lib/types';
import { byButton, click, findButton, mount, unmountAll } from '@/test/dom';

// Hundreds of random taps and reloads, in an order nobody would think of writing down. A small model beside the page says
// what the last tap asked for, and the page must show exactly that after every one of them.

/** The same taps on every run (mulberry32), so a failure can be looked at again by its seed. */
function dice(seed: number) {
  let a = seed;
  return (n: number) => {
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) % n;
  };
}

const settled = () => new Promise((done) => setTimeout(done, 0));

afterEach(() => {
  unmountAll();
  localStorage.clear();
});

const TOOLS = { Answers: 'questions', Fields: 'fields', 'Ask Sage': 'sage', Layers: 'layers' } as const;
const NAMES = Object.keys(TOOLS) as (keyof typeof TOOLS)[];

function Rail() {
  const drawer = useMapDrawer();
  return (
    <MemoryRouter>
      <MapDrawerProvider drawer={drawer}>
        <MapDrawer drawer={drawer} />
        {NAMES.map((name) => (
          <ToolSlot key={name} tool={TOOLS[name]}>
            <p>{`inside ${name}`}</p>
          </ToolSlot>
        ))}
      </MapDrawerProvider>
    </MemoryRouter>
  );
}

const openPanels = () =>
  [...document.querySelectorAll<HTMLElement>('[data-tool]')]
    .filter((slot) => !slot.closest('[hidden], .hidden, [aria-hidden="true"]'))
    .map((slot) => slot.dataset.tool);

describe('whatever is tapped, in any order', () => {
  it.each([1, 2, 3, 4])('one panel is open at most, and it is the last one asked for (taps %i)', async (seed) => {
    const roll = dice(seed);
    mount(<Rail />);
    await findButton('Layers');
    let want: string | undefined = openPanels()[0];
    for (let tap = 0; tap < 150; tap++) {
      const what = roll(12);
      if (what === 0) {
        unmountAll(); // the page is loaded again
        mount(<Rail />);
        await findButton('Layers');
      } else if (what === 1 && byButton('Close the drawer') && want) {
        click(await findButton('Close the drawer'));
        want = undefined;
      } else {
        const name = NAMES[roll(NAMES.length)];
        for (let times = roll(5) === 0 ? 2 : 1; times > 0; times--) {
          click(await findButton(name)); // now and then twice, as an impatient finger does
          want = want === TOOLS[name] ? undefined : TOOLS[name];
        }
      }
      await settled();
      expect(openPanels(), `after tap ${tap}`).toEqual(want ? [want] : []);
    }
  });
});

const box = [29.5, -2.1, 29.6, -2.0];
const land = (photo: string, kind: string): MapLayer => ({
  id: `${photo}-${kind}`,
  name: `${photo} ${kind}`,
  type: 'raster',
  bounds: box,
  metadata: { analysis_kind: kind, source_layer_id: photo },
});

describe('what is switched on', () => {
  const plain: MapLayer[] = [
    { id: 'farm', name: 'Murambi', type: 'raster', bounds: box },
    { id: 'plan', name: 'plan', type: 'vector', bounds: box },
  ];

  function Switches({ layers }: { layers: MapLayer[] }) {
    const { hidden, toggle } = useHiddenLayers(layers, true);
    const [borders, keepBorders] = useKeptSwitch('mundi.adminOutlines', true);
    const [hills, keepHills] = useKeptSwitch('mundi.terrain3d', false);
    return (
      <>
        {layers.map(({ id }) => (
          <button key={id} type="button" aria-pressed={!hidden.includes(id)} onClick={() => toggle(id)}>
            {id}
          </button>
        ))}
        <button type="button" aria-pressed={borders} onClick={() => keepBorders(!borders)}>
          borders
        </button>
        <button type="button" aria-pressed={hills} onClick={() => keepHills(!hills)}>
          hills
        </button>
      </>
    );
  }

  const isOn = (id: string) => byButton(id)?.getAttribute('aria-pressed') === 'true';

  it.each([5, 6, 7])('is what the last tap said, also after the page is loaded again (taps %i)', async (seed) => {
    const roll = dice(seed);
    const all = [...plain.map(({ id }) => id), 'borders', 'hills'];
    mount(<Switches layers={plain} />);
    await findButton('farm');
    const want = Object.fromEntries(all.map((id) => [id, isOn(id)]));
    for (let tap = 0; tap < 150; tap++) {
      if (roll(10) === 0) {
        unmountAll();
        mount(<Switches layers={plain} />);
        await findButton('farm');
      } else {
        const id = all[roll(all.length)];
        click(await findButton(id));
        want[id] = !want[id];
      }
      await settled();
      expect(Object.fromEntries(all.map((id) => [id, isOn(id)])), `after tap ${tap}`).toEqual(want);
    }
  });

  it.each([8, 9, 10])('is one map of the land at a time, a farm’s or a place’s, never both (taps %i)', async (seed) => {
    const roll = dice(seed);
    const kinds = ['satellite_plants', 'satellite_soil_moisture', 'land_slope'];
    const lands = ['photoA', 'photoB', 'cell:Kivumu'].flatMap((photo) => kinds.map((kind) => land(photo, kind)));
    const real = lands.filter((layer) => landLayer(layer));
    expect(real).toHaveLength(9); // the kinds above are kinds of the land
    const layers = [...plain, ...real];
    mount(<Switches layers={layers} />);
    await findButton('farm');
    for (let tap = 0; tap < 150; tap++) {
      const layer = real[roll(real.length)];
      const before = isOn(layer.id);
      click(await findButton(layer.id));
      await settled();
      const on = real.filter(({ id }) => isOn(id)).map((one) => landLayer(one)?.photo ?? '');
      expect(isOn(layer.id), `tap ${tap} on ${layer.id}`).toBe(!before);
      expect(new Set(on).size, `tap ${tap}: two maps of one photo`).toBe(on.length);
      expect(on.some(isPlace) && on.some((photo) => !isPlace(photo)), `tap ${tap}: a farm and a place at once`).toBe(false);
    }
  });
});
