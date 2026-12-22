import { afterEach, describe, expect, it } from 'vitest';
import { useHiddenLayers } from '@/hooks/useHiddenLayers';
import { useKeptSwitch } from '@/hooks/useKeptSwitch';
import { chosenBackground, keepBackground } from '@/lib/background';
import type { MapLayer } from '@/lib/types';
import { byText, click, findButton, findText, mount, unmountAll } from '@/test/dom';

const farm: MapLayer = { id: 'farm', name: 'Murambi', type: 'raster', bounds: [29.523, -2.03, 29.526, -2.027] };
const places: MapLayer = {
  id: 'places',
  name: '172 photos',
  type: 'vector',
  metadata: { original_format: 'photo_zip' },
  bounds: farm.bounds,
};
const LAYERS = [farm, places];

function Layers({ farmMap = true }: { farmMap?: boolean }) {
  const { hidden, byPerson, toggle } = useHiddenLayers(LAYERS, farmMap);
  return (
    <>
      <p>
        off: {hidden.join(' ') || 'none'}, by a person: {byPerson.join(' ') || 'none'}
      </p>
      {LAYERS.map(({ id }) => (
        <button key={id} type="button" onClick={() => toggle(id)}>
          {id}
        </button>
      ))}
    </>
  );
}

function Borders() {
  const [on, keep] = useKeptSwitch('ingabe.borders', true);
  return (
    <button type="button" onClick={() => keep(!on)}>
      borders {on ? 'on' : 'off'}
    </button>
  );
}

afterEach(() => {
  unmountAll();
  localStorage.clear();
});

describe('the layers that are off', () => {
  it('are the photo places at first, and nobody is said to have switched them off', async () => {
    mount(<Layers />);
    await findText('off: places, by a person: none');
  });

  it('follow the person, and stay as left when the map is opened again', async () => {
    mount(<Layers />);
    click(await findButton('places'));
    await findText('off: none, by a person: none');
    click(await findButton('farm'));
    await findText('off: farm, by a person: farm');
    unmountAll();
    mount(<Layers />);
    await findText('off: farm, by a person: farm');
  });

  it('are none at first outside a farm project, where the photo places are the work itself', async () => {
    mount(<Layers farmMap={false} />);
    await findText('off: none, by a person: none');
  });

  it('are the first ones again when what was kept cannot be read', async () => {
    localStorage.setItem('ingabe.layersShown', '{broken');
    mount(<Layers />);
    await findText('off: places, by a person: none');
    unmountAll();
    localStorage.setItem('ingabe.layersShown', 'null');
    mount(<Layers />);
    await findText('off: places, by a person: none');
  });
});

describe('a switch of the map', () => {
  it('starts as it is made and comes back as it was left', async () => {
    mount(<Borders />);
    click(await findButton('borders on'));
    await findButton('borders off');
    unmountAll();
    mount(<Borders />);
    await findButton('borders off');
    expect(byText('borders on')).toBeNull();
  });
});

describe('the background', () => {
  // until 21 Dec 2026 it was saved on the map: one person's choice changed the map for everyone
  it("is this device's own choice, and none until one is made", () => {
    expect(chosenBackground()).toBeNull();
    keepBackground('openstreetmap');
    expect(chosenBackground()).toBe('openstreetmap');
  });
});
