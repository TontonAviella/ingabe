import type { Map as MLMap } from 'maplibre-gl';
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { type LayerLegend, MapLegends } from '@/components/MapLegends';
import type { LandDay } from '@/hooks/useLandDay';
import { byText, click, findButton, findText, mount, unmountAll, unnamedControls } from '@/test/dom';

afterEach(() => {
  unmountAll();
  window.innerWidth = 1024;
});

/** A map whose layers declare these legends (the last one hidden when `hideLast`). */
function mapWith(legends: LayerLegend[], hideLast = false): MLMap {
  const layers = legends.map((legend, i) => ({ id: `layer-${i}`, metadata: { 'mundi:legend': legend } }));
  return {
    getStyle: () => ({ layers }),
    getLayoutProperty: (id: string) => (hideLast && id === `layer-${legends.length - 1}` ? 'none' : 'visible'),
    isStyleLoaded: () => true,
    on: vi.fn(),
    off: vi.fn(),
  } as unknown as MLMap;
}

const SHADES = ['#d73027', '#f46d43', '#fdae61', '#d9ef8b', '#a6d96a', '#66bd63', '#1a9850', '#006837'];
const RANGES = [
  'Below 0.1: bare soil',
  '0.1-0.2: sparse vegetation',
  '0.2-0.3',
  '0.3-0.4: cropland',
  '0.4-0.5',
  '0.5-0.6',
  '0.6-0.7',
  '0.7 and above',
];
const PLANTS: LayerLegend = {
  title: 'Plants from the satellite (NDVI), seen 19 Nov 2026',
  items: SHADES.map((color, i) => ({ label: RANGES[i], color })),
  name: 'Plants · NDVI',
  when: '19 Nov 2026',
  scale: {
    colors: SHADES,
    low: 0,
    high: 0.8,
    low_word: 'bare',
    high_word: 'dense',
    ticks: [
      { at: 0.3, label: '0.3' },
      { at: 0.6, label: '0.6' },
    ],
    mark: { at: 0.46, label: '0.46', says: 'A typical square of this photo reads 0.46.' },
  },
  notes: [{ label: 'Grey: seen earlier', color: '#9ca3af' }],
};
const SOIL: LayerLegend = {
  title: 'Soil moisture, 1-10 Nov 2026 (FAO estimate from 100 m readings), first estimate',
  items: [{ label: '67%, 62-76% across the photo', color: '#a9d6ff' }],
  name: 'Soil moisture',
  when: '1-10 Nov 2026',
  value: '67%',
  value_note: '62-76% across the photo',
  gauge: {
    low: 40,
    high: 75,
    from: 62,
    to: 76,
    low_label: '40%',
    high_label: '75%',
    caption: 'over the year before',
    says: 'Close to its wettest of the past year.',
  },
  notes: [{ label: "FAO's first estimate, 100 m squares" }],
};
const RISK: LayerLegend = {
  title: 'Flood risk',
  items: [
    { label: 'Low', color: '#2c7bb6' },
    { label: 'High', range: 'over 0.7', color: '#d7191c' },
  ],
};

const percent = (el: Element | null, side: 'left' | 'width') => Number.parseFloat((el as HTMLElement).style[side]);

// Roger, 2026-11-23: the key was a white box with two lists of thirteen swatches; it must be professional and
// minimal, and say what it has to say in a creative way.
describe("the map's key", () => {
  it('shows a scale as one strip with the picture own value marked, not as a list of swatches', async () => {
    mount(<MapLegends map={mapWith([PLANTS])} />);
    await findText('Plants · NDVI');
    expect(byText('19 Nov 2026')).not.toBeNull();
    const section = document.querySelector('section[aria-label="Plants from the satellite (NDVI), seen 19 Nov 2026"]') as HTMLElement;
    // every shade is on the strip, and says its range to a pointer held over it
    const strip = [...section.querySelectorAll<HTMLElement>('span[title]')].filter((el) => RANGES.includes(el.title));
    expect(strip.map((el) => el.title)).toEqual(RANGES);
    expect(byText('0.2-0.3')).toBeNull(); // no row for each shade
    // the photo's typical square, 0.46 of the way from 0 to 0.8
    const mark = byText('0.46') as HTMLElement;
    expect(percent(mark, 'left')).toBeCloseTo(57.5, 1);
    expect(mark.title).toBe('A typical square of this photo reads 0.46.');
    expect(byText('bare')).not.toBeNull();
    expect(byText('dense')).not.toBeNull();
    expect(percent(byText('0.3'), 'left')).toBeCloseTo(37.5, 1);
    expect(byText('Grey: seen earlier')).not.toBeNull();
  });

  it('shows one reading as a figure and a gauge of where it sits in its range', async () => {
    mount(<MapLegends map={mapWith([PLANTS, SOIL])} />);
    await findText('Soil moisture');
    expect(byText('67%')).not.toBeNull();
    expect(byText('62-76% across the photo')).not.toBeNull();
    const gauge = document.querySelector('[title="Close to its wettest of the past year."]') as HTMLElement;
    const band = gauge.querySelector('span.absolute') as HTMLElement;
    // 62% is 62.9% of the way from 40% to 75%; 76% is past the end, so the band ends at the end
    expect(percent(band, 'left')).toBeCloseTo(62.86, 1);
    expect(percent(band, 'left') + percent(band, 'width')).toBeCloseTo(100, 1);
    expect(band.style.backgroundColor).toBe('rgb(169, 214, 255)'); // the ink the map draws it in
    expect(byText('40%')).not.toBeNull();
    expect(byText('75%')).not.toBeNull();
    expect(byText('over the year before')).not.toBeNull();
    expect(byText("FAO's first estimate, 100 m squares")).not.toBeNull();
  });

  it('keeps a short list for a layer that only names its colours, and leaves out a hidden layer', async () => {
    mount(<MapLegends map={mapWith([RISK, SOIL], true)} />);
    await findText('Flood risk');
    expect(byText('Low')).not.toBeNull();
    expect(byText('High (over 0.7)')).not.toBeNull();
    expect(byText('Soil moisture')).toBeNull();
  });

  it('can be put away and brought back, and every control has a name', async () => {
    mount(<MapLegends map={mapWith([PLANTS, SOIL])} />);
    click(await findButton('Hide the legend'));
    click(await findButton(/^Legend/));
    await findText('Plants · NDVI');
    expect(unnamedControls()).toEqual([]);
  });

  // Roger, 2026-12-23, on a phone: "you can't see numbers and know what's the purpose in few seconds"
  describe('of a map with a figure', () => {
    const GROWTH: LayerLegend = {
      ...PLANTS,
      title: 'Growth, 29 Nov to 22 Dec',
      name: 'Growth · NDVI',
      when: '29 Nov to 22 Dec',
      value: '+0.25',
      value_note: 'greener since 29 Nov',
      use: 'How much greener the plants became.',
      scale: { ...PLANTS.scale!, mark: { at: 0.46, says: 'A typical place here reads +0.25.' } },
    };
    const text = () => document.body.textContent ?? '';

    it('says on a phone, with nothing pressed, what it is, its figure, what that means and what it is for', async () => {
      window.innerWidth = 390;
      mount(<MapLegends map={mapWith([GROWTH])} />);
      await findText('+0.25');
      for (const said of ['Growth · NDVI', '29 Nov to 22 Dec', 'greener since 29 Nov', GROWTH.use]) expect(text()).toContain(said);
      click(await findButton(/^Legend: Growth/));
      await findText('0.3'); // the rest: where the colours change
    });

    it('is one line while a sheet covers half the phone, and leaves an open field the room', async () => {
      window.innerWidth = 390;
      mount(<MapLegends map={mapWith([GROWTH])} over="layers" />);
      await findText('+0.25');
      expect(text()).toContain('greener since 29 Nov');
      expect(text()).not.toContain('How much greener');
      unmountAll();
      const host = mount(<MapLegends map={mapWith([GROWTH])} over="fields" land />);
      await new Promise((resolve) => setTimeout(resolve, 50));
      expect(host.textContent).toBe('');
    });

    it('says on a computer that the figure is the whole farm’s while one field is open', async () => {
      mount(<MapLegends map={mapWith([GROWTH])} land />);
      await findText('greener since 29 Nov, whole farm');
    });
  });

  // Roger, 2026-12-24: "what if someone can choose to change the dates and the numbers changes"
  describe('of a map of the land', () => {
    const FIGURE: LayerLegend = { ...PLANTS, value: '0.63', value_note: 'thick plants', use: 'How much of the ground green plants cover.' };
    const choose = vi.fn();
    const DATES: LandDay = {
      layerId: 'Lplants',
      photo: 'photo',
      days: {
        newest: '22 Dec',
        quick: [{ says: 'A month ago', day: '2026-11-29', when: '29 Nov' }],
        days: [
          { day: '2026-11-29', when: '29 Nov' },
          { day: '2026-08-31', when: '31 Aug' },
          { day: '2026-08-21', when: '21 Aug' },
        ],
        note: 'Days when clouds hid part of the farm are left out.',
      },
      day: null,
      choose,
      isNew: false,
      reading: false,
      problem: null,
      fields: null,
    };
    const onMap = (from: string) => {
      const map = mapWith([FIGURE]);
      const [layer] = map.getStyle().layers as unknown as { source?: string }[];
      layer.source = from;
      return map;
    };

    it('has its date as a button that opens the days there are, by month', async () => {
      mount(<MapLegends map={onMap('Lplants')} dates={DATES} />);
      const date = await findButton('19 Nov 2026. Choose another date');
      expect(document.body.textContent).not.toContain('A month ago');
      click(date);
      await findButton(/^A month ago/);
      expect(byText('Aug 2026')).not.toBeNull();
      expect([...document.querySelectorAll('li button')].map((day) => day.textContent)).toEqual(['29', '21', '31']);
      click(await findButton('31 Aug'));
      expect(choose).toHaveBeenLastCalledWith('2026-08-31');
      expect(unnamedControls()).toEqual([]);
    });

    it('says "new" beside the date to somebody who has not seen that picture, and not beside an earlier day', async () => {
      mount(<MapLegends map={onMap('Lplants')} dates={{ ...DATES, isNew: true }} />);
      const date = await findButton('19 Nov 2026, new since your last visit. Choose another date');
      expect(date.textContent).toBe('19 Nov 2026new');
      click(date);
      await findButton(/^Newest22 Dec, new since your last visit/);
      unmountAll();
      mount(<MapLegends map={onMap('land-on-a-day')} dates={{ ...DATES, isNew: true, day: '2026-08-31' }} />);
      await findButton('19 Nov 2026. Choose another date');
    });

    it('says which day is not the newest, and goes back in one press', async () => {
      mount(<MapLegends map={onMap('land-on-a-day')} dates={{ ...DATES, day: '2026-08-31', problem: 'That day could not be read.' }} />);
      click(await findButton('Back to the newest'));
      expect(choose).toHaveBeenLastCalledWith(null);
      expect(byText('That day could not be read.')).not.toBeNull();
    });

    it('speaks of the chosen day alone, also while the layer under it is still there', async () => {
      const map = mapWith([FIGURE, { ...FIGURE, value: '0.10', when: '23 Oct 2026' }]);
      const [stored, chosen] = map.getStyle().layers as unknown as { source?: string }[];
      stored.source = 'Lplants';
      chosen.source = 'land-on-a-day';
      mount(<MapLegends map={map} dates={{ ...DATES, day: '2026-10-23' }} />);
      await findText('0.10');
      expect(byText('0.63')).toBeNull();
    });

    it('never shows a phone the figures of an earlier day without the day', async () => {
      window.innerWidth = 390;
      mount(<MapLegends map={onMap('land-on-a-day')} land dates={{ ...DATES, day: '2026-08-31' }} />);
      await findText('19 Nov 2026');
      unmountAll();
      mount(<MapLegends map={onMap('Lplants')} dates={DATES} />);
      click(await findButton('19 Nov 2026. Choose another date')); // one press, though the key is put away
      await findButton(/^A month ago/);
    });

    it('folds up on a phone once a day is chosen, so the farm of that day is seen, and still says what went wrong', async () => {
      window.innerWidth = 390;
      mount(<MapLegends map={onMap('Lplants')} dates={{ ...DATES, problem: 'That day could not be read.' }} />);
      await findText('That day could not be read.');
      click(await findButton('19 Nov 2026. Choose another date'));
      click(await findButton('31 Aug'));
      expect(choose).toHaveBeenLastCalledWith('2026-08-31');
      await findButton(/^Legend: /);
      expect(document.querySelector('[aria-label="Choose a date"]')).toBeNull();
    });

    it('leaves another layer’s date as it is', async () => {
      mount(<MapLegends map={onMap('Lother')} dates={DATES} />);
      await findText('19 Nov 2026');
      expect(document.querySelector('button[aria-label*="Choose another date"]')).toBeNull();
    });
  });

  // Roger, 2026-12-24: "it capture the whole story ... you can teach even child", and then "emphasize to show the stage or level"
  describe('of a map with its land drawn', () => {
    const DRAWN: LayerLegend = {
      ...PLANTS,
      scene: 'plants',
      levels: [
        { name: 'Bare', to: 0.125 },
        { name: 'Thin', to: 0.375 },
        { name: 'Green', to: 0.75 },
        { name: 'Thick', to: 1 },
      ],
      level: 3,
      word: 'Thick plants',
      value: '0.63',
      use: 'How much of the ground green plants cover.',
      scale: { ...PLANTS.scale!, mark: { at: 0.63, says: 'A typical square of this photo reads 0.63.' } },
    };
    const text = () => document.body.textContent ?? '';

    it.each([390, 1280])('leads with the drawing, the level by name, its word, its figure and what is measured (%i px)', async (width) => {
      window.innerWidth = width;
      mount(<MapLegends map={mapWith([DRAWN])} />);
      await findText('Thick plants');
      expect(document.querySelector('[data-testid="scene-plants"]')).not.toBeNull();
      for (const said of ['0.63', '19 Nov 2026', 'How much of the ground green plants cover.']) expect(text()).toContain(said);
      // the level the land is at stands out among the others, and takes its own part of the strip
      const levels = ['Bare', 'Thin', 'Green', 'Thick'].map((name) => byText(name) as HTMLElement);
      expect(levels.map((level) => level.className.includes('font-semibold'))).toEqual([false, false, false, true]);
      expect(levels.map((level) => percent(level, 'width'))).toEqual([12.5, 25, 37.5, 25]);
    });

    it('says all of it in the name of its button, for who does not see the drawing', async () => {
      window.innerWidth = 390;
      mount(<MapLegends map={mapWith([DRAWN])} />);
      await findButton(
        'Legend: Plants from the satellite (NDVI), seen 19 Nov 2026. Thick plants, 0.63. How much of the ground green plants cover.',
      );
    });

    it('is one line with a small drawing while a sheet covers half the phone', async () => {
      window.innerWidth = 390;
      mount(<MapLegends map={mapWith([DRAWN])} over="layers" />);
      await findText('Thick plants');
      expect(document.querySelector('[data-testid="scene-plants"]')).toBeNull();
      expect(text()).not.toContain('How much of the ground');
    });

    // Roger, 2026-12-28: the whole key and a parcel's card hid the parcel between them
    describe('opened whole', () => {
      const whole = () => document.querySelector('[data-testid="scene-plants"]') !== null;
      /** A page on which things can be opened over the map and closed again, at a width that can change. */
      const Page = ({ map }: { map: MLMap }) => {
        const [over, setOver] = useState<string | null>(null);
        const [, again] = useState(0);
        return (
          <>
            {['parcel 1', 'parcel 2'].map((name) => (
              <button key={name} type="button" onClick={() => setOver(name)}>
                Tap {name}
              </button>
            ))}
            <button type="button" onClick={() => setOver(null)}>
              Close it
            </button>
            <button type="button" onClick={() => again((n) => n + 1)}>
              Draw again
            </button>
            <MapLegends map={map} over={over} />
          </>
        );
      };

      it('on a phone is one line over each thing that opens, and whole again only when asked or when nothing is open', async () => {
        window.innerWidth = 390;
        mount(<Page map={mapWith([DRAWN])} />);
        click(await findButton(/^Legend: Plants/));
        await findButton('Hide the legend');
        click(await findButton('Tap parcel 1'));
        click(await findButton(/^Legend: Plants/)); // one line now, opened over parcel 1
        await findButton('Hide the legend');
        expect(whole()).toBe(true);
        click(await findButton('Tap parcel 2'));
        await findButton(/^Legend: Plants/);
        expect(whole()).toBe(false);
        click(await findButton(/^Legend: Plants/));
        await findButton('Hide the legend');
        click(await findButton('Close it'));
        await findButton('Hide the legend'); // as it was left
        click(await findButton('Tap parcel 2')); // the same one once more
        await findButton(/^Legend: Plants/);
      });

      it('is whole again on a computer whose window was narrow for a moment', async () => {
        window.innerWidth = 1280;
        mount(<Page map={mapWith([DRAWN])} />);
        click(await findButton('Tap parcel 1'));
        await findButton('Hide the legend'); // a card lies beside it there
        window.innerWidth = 700;
        click(await findButton('Draw again'));
        await findButton(/^Legend: Plants/);
        window.innerWidth = 1280;
        click(await findButton('Draw again'));
        await findButton('Hide the legend');
      });
    });

    it('gives what is open its room on a phone held sideways', async () => {
      const upright = window.innerHeight;
      [window.innerWidth, window.innerHeight] = [844, 390];
      const host = mount(<MapLegends map={mapWith([DRAWN])} over="layers" />);
      await new Promise((resolve) => setTimeout(resolve, 50));
      expect(host.textContent).toBe('');
      unmountAll();
      mount(<MapLegends map={mapWith([DRAWN])} />);
      await findText('Thick plants');
      window.innerHeight = upright;
    });

    it('is one line on a phone too short for the farm under it, and says its day', async () => {
      window.innerWidth = 375;
      const tall = window.innerHeight;
      window.innerHeight = 667;
      mount(<MapLegends map={mapWith([DRAWN])} />);
      await findText('Thick plants');
      window.innerHeight = tall;
      expect(document.querySelector('[data-testid="scene-plants"]')).toBeNull();
      expect(text()).toContain('Plants, 19 Nov 2026');
    });

    it('draws a land without a figure too, and lights no level', async () => {
      const none = { level: undefined, word: undefined, value: undefined };
      mount(<MapLegends map={mapWith([{ ...DRAWN, ...none, scale: { ...DRAWN.scale!, mark: undefined } }])} />);
      await findText('Thick');
      expect(byText('Thick')?.className).not.toContain('font-semibold');
    });
  });

  it('keeps the keyboard on the button that takes the place of the one pressed', async () => {
    mount(<MapLegends map={mapWith([PLANTS])} />);
    click(await findButton('Hide the legend'));
    const show = await findButton('Legend');
    await vi.waitFor(() => expect(document.activeElement).toBe(show));
    click(show);
    const hide = await findButton('Hide the legend');
    await vi.waitFor(() => expect(document.activeElement).toBe(hide));
  });

  it('shows two layers with one title as two blocks, and a mark or a band past the end at the end', async () => {
    const other: LayerLegend = { ...PLANTS, scale: { ...PLANTS.scale!, mark: { at: 1.4, label: '0.92', says: 'High.' } } };
    const dry: LayerLegend = { ...SOIL, gauge: { ...SOIL.gauge!, from: 20, to: 30 } };
    mount(<MapLegends map={mapWith([PLANTS, other, dry])} />);
    await findText('0.92');
    expect(document.querySelectorAll('section[aria-label^="Plants from the satellite"]')).toHaveLength(2);
    expect(percent(byText('0.92'), 'left')).toBe(92); // the figure stays inside the card; its tick is at the end
    const band = document.querySelector('[title="Close to its wettest of the past year."] span.absolute') as HTMLElement;
    expect(percent(band, 'left')).toBe(0); // below the year's range: at its start, still wide enough to see
    expect(percent(band, 'width')).toBe(4);
  });

  it('shows a layer that has a reading and no colours to list', async () => {
    mount(<MapLegends map={mapWith([{ ...SOIL, items: [] }])} />);
    await findText('67%');
    expect(byText('Soil moisture')).not.toBeNull();
  });

  it('waits behind its button on a phone, where the map is small', async () => {
    window.innerWidth = 390;
    mount(<MapLegends map={mapWith([PLANTS])} />);
    await findButton('Legend');
    expect(byText('Plants · NDVI')).toBeNull();
  });

  it('shows nothing when no layer on the map has a key', () => {
    const host = mount(<MapLegends map={mapWith([])} />);
    expect(host.textContent).toBe('');
  });
});
