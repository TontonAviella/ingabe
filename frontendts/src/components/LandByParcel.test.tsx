import type { Map as MLMap } from 'maplibre-gl';
import { type ReactNode, useState } from 'react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { InPlace } from '@/components/InPlace';
import { LandByParcel } from '@/components/LandByParcel';
import { FoundPlots } from '@/components/PlotList';
import { useLandByParcel } from '@/hooks/useLandByParcel';
import { type LandWithFields, type OpenParcel, type ParcelsInView, useParcelFromSage } from '@/hooks/useParcels';
import { LandPlacesProvider, useLandPlaces } from '@/lib/landPlaces';
import { byButton, byText, click, mount, unmountAll } from '@/test/dom';
import { parcel } from '@/test/parcels';

const LANDS = [
  {
    upi: '9/01/01/01/12',
    number: '12',
    size: '0.27 ha (2,725 m²)',
    covered: '400 m²',
    fields: [
      { called: 'Field 1', name: 'Field 1', part: 'nearly all of the field', most: true },
      { called: 'Plot 3', name: 'Plot 3', part: 'about 20% of the field', most: false },
    ],
  },
  {
    upi: '9/01/01/01/13',
    number: '13',
    size: '500 m²',
    covered: '300 m²',
    fields: [{ called: 'Plot 3', name: 'Plot 3', part: 'about 80% of the field', most: true }],
  },
];
const asked = vi.fn();
let byNumber: () => Response;
let fields: LandWithFields[];
let fieldsOf: (photo: string) => Promise<Response>;

beforeEach(() => {
  fields = LANDS;
  fieldsOf = async () => Response.json({ parcels: fields });
  byNumber = () =>
    Response.json({
      type: 'FeatureCollection',
      features: [parcel('12').parcel],
      read_on: '2026-12-28',
      source: 'The parcel map',
      lines_m: 2,
    });
  vi.stubGlobal('fetch', async (url: string) => {
    asked(url);
    return url.includes('by-number') ? byNumber() : fieldsOf(url.split('/')[3]);
  });
});
afterEach(() => {
  unmountAll();
  asked.mockClear();
  vi.unstubAllGlobals();
});

const seen = (parcels: OpenParcel[], more: Partial<ParcelsInView> = {}): ParcelsInView => ({
  there: true,
  close: true,
  parcels,
  reading: false,
  away: false,
  cut: false,
  ...more,
});

/** Fourteen plots, two on a parcel: 1 and 14 on the first, 2 and 13 on the next. */
const PAIRS = Array.from({ length: 7 }, (_, i) => ({
  upi: `9/01/01/01/${i + 1}`,
  number: `${i + 1}`,
  size: null,
  covered: null,
  fields: [i + 1, 14 - i].map((n) => ({ called: `Plot ${n}`, name: `Plot ${n}`, part: null, most: true })),
}));

/** A panel that lists the fields of a photo, as FieldTaps and FoundPlots do. */
function Rows({ called, photo = 'L1', list = 'Its own list' }: { called: string[]; photo?: string; list?: string }) {
  const places = useLandPlaces(photo, true, called);
  return (
    <ul aria-label={list}>
      {called.map((name) => (
        <InPlace key={name} at={places.of(name)}>
          <li>
            <button type="button" data-land={name}>
              {name}
            </button>
          </li>
        </InPlace>
      ))}
    </ul>
  );
}

const type = (text: string) => {
  const box = document.querySelector<HTMLInputElement>('[aria-label="Find a parcel by its number"]');
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(box, text);
  box?.dispatchEvent(new Event('input', { bubbles: true }));
};
/** Types a parcel's number and asks for it. */
async function find(number: string) {
  await vi.waitFor(() => expect(byButton('Find it')).not.toBeNull());
  type(number);
  await vi.waitFor(() => expect(byButton('Find it')?.disabled).toBe(false));
  click(byButton('Find it') as Element);
}

const zoomed = vi.fn();
function Panel({
  view,
  photos = ['L1'],
  map = null,
  children,
}: {
  view: ParcelsInView;
  photos?: string[];
  map?: MLMap | null;
  children?: ReactNode;
}) {
  const [open, setOpen] = useState<OpenParcel | null>(null);
  const land = useLandByParcel(photos, true, true, open);
  return (
    <LandPlacesProvider value={land.places}>
      <LandByParcel
        map={map}
        seen={view}
        on
        open={open}
        onOpen={setOpen}
        lands={land.lands}
        fieldsKnown={land.fieldsKnown}
        setPlace={land.setPlace}
        onZoom={zoomed}
        hidden={false}
      />
      {children ?? (photos.length > 0 && <Rows called={['Field 1', 'Plot 3', 'Plot 9']} />)}
    </LandPlacesProvider>
  );
}
const under = (name: string) => [...document.querySelectorAll(`[aria-label="${name}"] li`)].map((row) => row.textContent);

it('stands each field under the parcel that has most of it, and one that is not known yet in its own list', async () => {
  mount(<Panel view={seen([parcel('12'), parcel('13')])} />);
  await vi.waitFor(() => expect(under('Parcel 12')).toEqual(['Field 1']));
  expect(under('Parcel 13')).toEqual(['Plot 3']);
  expect(under('Its own list')).toEqual(['Plot 9']);
});

it('gives a parcel that the photo goes by one row, with the fields outlined on it under it', async () => {
  const itself = { called: 'Parcel 12', name: 'Parcel 12', part: 'nearly all of the field', most: true, itself: true };
  fields = [{ ...LANDS[0], fields: [LANDS[0].fields[0], itself] }, LANDS[1]];
  const view = seen([parcel('12'), parcel('13')]);
  const heading = (name: string) => document.querySelector<HTMLElement>(`[aria-label="${name}"] > div`);
  mount(
    <Panel view={view}>
      <Rows called={['Field 1']} />
    </Panel>,
  );
  await vi.waitFor(() => expect(under('Parcel 12')).toEqual(['Field 1']));
  expect(heading('Parcel 12')).not.toBeNull(); // its own row is not there yet: the heading says whose land the field is on
  unmountAll();
  mount(
    <Panel view={view}>
      <Rows called={['Field 1']} />
      <Rows called={['Parcel 12']} list="The photo's parcels" />
    </Panel>,
  );
  await vi.waitFor(() => expect(under('Parcel 12')).toEqual(['Field 1', 'Parcel 12']));
  // how many there are is said with them (drone_cards), not a second count of what is in view
  expect(document.body.textContent).not.toContain('in view');
});

it('lists a parcel with all of its plots before "more", or not at all', async () => {
  fields = PAIRS;
  const rows = Array.from({ length: 14 }, (_, i) => ({
    number: i + 1,
    name: `Plot ${i + 1}`,
    called: `Plot ${i + 1}`,
    value: ' 300 m²',
    share: 0,
    rate: null,
  }));
  function Plots() {
    const [all, setAll] = useState(false);
    const nothing = () => undefined;
    return <FoundPlots photo="L1" said="" rows={rows} all={all} onAll={setAll} lit={null} onLight={nothing} onOpen={nothing} />;
  }
  mount(
    <Panel view={seen([])}>
      <Plots />
    </Panel>,
  );
  const names = (parcelName: string) => under(parcelName).map((row) => row?.match(/^Plot \d+/)?.[0]);
  await vi.waitFor(() => expect(names('Parcel 1')).toEqual(['Plot 1', 'Plot 14']));
  await vi.waitFor(() => expect(byButton('Show 2 more')).not.toBeNull());
  expect(names('Parcel 6')).toEqual(['Plot 6', 'Plot 9']);
  expect(names('Parcel 7')).toEqual([]);
  click(byButton('Show 2 more') as Element);
  await vi.waitFor(() => expect(names('Parcel 7')).toEqual(['Plot 7', 'Plot 8']));
});

it('opens a parcel with all the fields on it, and how much of one that lies on two is here', async () => {
  mount(<Panel view={seen([parcel('12'), parcel('13')])} />);
  await vi.waitFor(() => expect(under('Parcel 12')).toEqual(['Field 1']));
  click(byButton(/^Parcel 12/) as Element);
  await vi.waitFor(() => expect(byText('Fields on it, covering 400 m²')).not.toBeNull());
  await vi.waitFor(() => expect(under('Parcel 12')).toEqual(['Field 1', 'Plot 3']));
  expect(byText('Plot 3: about 20% of it is here.')).not.toBeNull();
  expect(under('Its own list')).toEqual([]); // the rest waits until the card is closed
  expect(zoomed).toHaveBeenCalled();
  click(byButton('All land') as Element);
  await vi.waitFor(() => expect(under('Its own list')).toEqual(['Plot 9']));
});

it('says that there is no field on a parcel only once the land of every field is known, and keeps the fields in reach', async () => {
  let answer: (response: Response) => void = () => undefined;
  fieldsOf = () => new Promise((resolve) => (answer = resolve));
  mount(<Panel view={seen([parcel('12'), parcel('99')])} />);
  await find('9/01/01/01/12');
  await vi.waitFor(() => expect(byText('Looking for the fields on it…')).not.toBeNull());
  expect(byText('No field on it yet.')).toBeNull();
  answer(Response.json({ parcels: LANDS }));
  await vi.waitFor(() => expect(under('Parcel 12')).toEqual(['Field 1', 'Plot 3']));
  unmountAll();

  fieldsOf = async () => Response.json({ detail: 'You may not see this photo.' }, { status: 403 });
  mount(<Panel view={seen([parcel('12')])} />);
  await vi.waitFor(() => expect(under('Its own list')).toEqual(['Field 1', 'Plot 3', 'Plot 9']));
  await find('9/01/01/01/12');
  await vi.waitFor(() => expect(byText('Its fields cannot be looked up just now.')).not.toBeNull());
});

it('does not say so while it asks about a field that was just drawn, nor when that cannot be told', async () => {
  fields = [];
  let add: (called: string[]) => void = () => undefined;
  function Growing() {
    const [called, setCalled] = useState<string[]>([]);
    add = setCalled;
    return <Rows called={called} />;
  }
  mount(
    <Panel view={seen([parcel('12')])}>
      <Growing />
    </Panel>,
  );
  await find('9/01/01/01/12');
  await vi.waitFor(() => expect(byText('No field on it yet.')).not.toBeNull());
  let answer: (response: Response) => void = () => undefined;
  fieldsOf = () => new Promise((resolve) => (answer = resolve));
  add(['Field 1']);
  await vi.waitFor(() => expect(byText('Looking for the fields on it…')).not.toBeNull());
  answer(Response.json({ detail: 'No.' }, { status: 403 }));
  await vi.waitFor(() => expect(byText('Its fields cannot be looked up just now.')).not.toBeNull());
  expect(byText('No field on it yet.')).toBeNull();
});

it('lists the fields of every photo by the land, each photo with its own Plot 3', async () => {
  const other = [{ ...LANDS[1], covered: '100 m²', fields: [{ called: 'Plot 3', name: 'Plot 3', part: null, most: true }] }];
  fieldsOf = async (photo) => Response.json({ parcels: photo === 'L1' ? LANDS : other });
  mount(
    <Panel photos={['L1', 'L2']} view={seen([parcel('13')])}>
      <Rows called={['Field 1', 'Plot 3']} />
      <Rows photo="L2" list="The other list" called={['Plot 3']} />
    </Panel>,
  );
  await vi.waitFor(() => expect(under('Parcel 13')).toEqual(['Plot 3', 'Plot 3']));
  expect(under('The other list')).toEqual([]);
});

it('asks for the land again when a list has a field that it does not know, once', async () => {
  fields = [];
  const asks = () => asked.mock.calls.filter(([url]) => url.endsWith('/parcels/fields')).length;
  let add: (called: string[]) => void = () => undefined;
  function Growing() {
    const [called, setCalled] = useState<string[]>([]);
    add = setCalled;
    return <Rows called={called} />;
  }
  mount(
    <Panel view={seen([])}>
      <Growing />
    </Panel>,
  );
  await vi.waitFor(() => expect(asks()).toBe(1));
  fields = LANDS; // the plots of the photo were found in the meantime
  add(['Field 1', 'Plot 3', 'Plot 9']);
  await vi.waitFor(() => expect(under('Parcel 13')).toEqual(['Plot 3']));
  expect(under('Its own list')).toEqual(['Plot 9']);
  expect(asks()).toBeLessThanOrEqual(3); // Plot 9 stays unknown, and is asked for once
});

it('takes the keys back to the parcel that was open', async () => {
  mount(<Panel view={seen([parcel('12'), parcel('13')])} />);
  await vi.waitFor(() => expect(under('Parcel 13')).toEqual(['Plot 3']));
  byButton(/^Parcel 13/)?.focus();
  click(byButton(/^Parcel 13/) as Element);
  await vi.waitFor(() => expect(document.activeElement?.tagName).toBe('H3'));
  byButton('All land')?.focus();
  click(byButton('All land') as Element);
  await vi.waitFor(() => expect(document.activeElement?.textContent).toMatch(/^Parcel 13/));
});

it.each([
  [{ reading: true }, 'At least 1 farm parcel in view, 0.27 ha together. Reading the rest…'],
  [{ away: true }, 'At least 1 farm parcel in view, 0.27 ha together. The land register does not answer for the rest just now.'],
  [{ cut: true }, 'At least 1 farm parcel in view, 0.27 ha together. Zoom in to see them all.'],
])('says that a count is not the whole one: %o', async (state, says) => {
  mount(<Panel photos={[]} view={seen([parcel('12')], state)} />);
  await vi.waitFor(() => expect(byText(says)).not.toBeNull());
});

it('counts the farm parcels in view and what they are together, and lists the largest where there is no field', async () => {
  const town = parcel('20', { farm: false, area_m2: 9000 });
  mount(
    <Panel photos={[]} view={seen([parcel('12', { area_m2: 4000 }), parcel('13', { area_m2: 8000, size: '0.8 ha (8,000 m²)' }), town])} />,
  );
  await vi.waitFor(() => expect(byText('2 farm parcels in view, 1.2 ha together. Tap one to open it.')).not.toBeNull());
  expect(
    [...document.querySelectorAll('[aria-label^="Parcels in view"] li')].map((row) => row.textContent?.match(/Parcel \d+/)?.[0]),
  ).toEqual(['Parcel 13', 'Parcel 12']);
});

it('counts all parcels where none is farm land, as in a town', async () => {
  const town = ['20', '21'].map((number) => parcel(number, { farm: false, area_m2: 300 }));
  mount(<Panel photos={[]} view={seen(town)} />);
  await vi.waitFor(() => expect(byText(/^2 parcels in view, 0.06 ha together/)).not.toBeNull());
});

it('leaves out what lies outside the map', async () => {
  const map = {
    project: ([lon]: [number, number]) => ({ x: lon > 30 ? 100 : -5, y: 100 }),
    getContainer: () => ({ clientWidth: 800, clientHeight: 600 }),
    on: vi.fn(),
    off: vi.fn(),
  } as unknown as MLMap;
  mount(<Panel photos={[]} map={map} view={seen([parcel('12'), parcel('13', { at: [29, -2.1] })])} />);
  await vi.waitFor(() => expect(byText(/^1 farm parcel in view/)).not.toBeNull());
});

it.each([
  [{ close: false }, 'Zoom in to see the registered parcels.'],
  [{ reading: true }, 'Reading the land register…'],
  [{ away: true }, 'The land register is not answering just now.'],
  [{ cut: true }, 'No registered parcels around the middle of the map.'],
  [{}, 'No registered parcels here.'],
])('says why no parcel is listed: %o', async (state, says) => {
  mount(<Panel photos={[]} view={seen([], state)} />);
  await vi.waitFor(() => expect(byText(says)).not.toBeNull());
});

it('finds a parcel by its number, or says in the server’s own line why it cannot', async () => {
  mount(<Panel photos={[]} view={seen([])} />);
  await vi.waitFor(() => expect(byText('No registered parcels here.')).not.toBeNull());
  byNumber = () => Response.json({ detail: 'The land register’s map has no parcel 9/01/01/01/99.' }, { status: 404 });
  await find('9/1/1/1/99');
  await vi.waitFor(() => expect(byText('The land register’s map has no parcel 9/01/01/01/99.')).not.toBeNull());
  expect(asked.mock.lastCall?.[0]).toContain('upi=9%2F1%2F1%2F1%2F99');
  byNumber = () =>
    Response.json({
      type: 'FeatureCollection',
      features: [parcel('12').parcel],
      read_on: '2026-12-28',
      source: 'The parcel map',
      lines_m: 2,
    });
  click(byButton('Find it') as Element);
  await vi.waitFor(() => expect(byText('No field on it yet.')).not.toBeNull());
});

it('opens the parcel that Sage shows, once for each time she does, unless the person went on meanwhile', async () => {
  const opened = vi.fn();
  let show: (upi: string) => void = () => undefined;
  let wanted = true;
  function Page() {
    const [shown, setShown] = useState<{ upi: string } | null>({ upi: '9/01/01/01/12' });
    show = (upi) => setShown({ upi });
    useParcelFromSage(shown, { waiting: () => () => wanted, onTaken: () => setShown(null), onOpen: opened });
    return null;
  }
  mount(<Page />);
  await vi.waitFor(() => expect(opened).toHaveBeenCalledTimes(1));
  expect(opened.mock.calls[0][0].parcel.properties.number).toBe('12');
  show('9/01/01/01/12');
  await vi.waitFor(() => expect(opened).toHaveBeenCalledTimes(2));
  wanted = false;
  show('9/01/01/01/12');
  await vi.waitFor(() => expect(asked).toHaveBeenCalledTimes(3));
  await new Promise((done) => setTimeout(done, 20));
  expect(opened).toHaveBeenCalledTimes(2);
});
