import { apiFetch } from '@mundi/ee';
import type { Map as MLMap } from 'maplibre-gl';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DroneCards } from '@/components/DroneCards';
import { MayEdit } from '@/lib/mayEdit';
import { allByText, byButton, byText, click, findButton, findBy, findText, mount, unmountAll } from '@/test/dom';

// What a person adds to a drone photo's answers and takes out again: their documents, and what really grows in a plot.
vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));
const fetchMock = vi.mocked(apiFetch);

const CARD = { id: 'soil', service: 4, service_name: 'Land', question: 'What does the soil need?', preview: '', status_label: 'Ready' };
const DECK = {
  photo: { summary: '', layer_id: 'L1', name: 'Hill', place: null, area_ha: 2, bounds: null },
  for_you: [{ ...CARD, status: 'ready' }],
  services: [{ id: 4, name: 'Land', cards: [{ ...CARD, status: 'ready' }] }],
  order: ['soil'],
  later: [],
  ask_sage: [],
  seed: 0,
};
const ANSWER = {
  ...CARD,
  status: 'ready',
  what: 'The soil is sour.',
  why: 'It matters.',
  todo: 'Add lime.',
  how_sure: { level: 'medium', label: 'Medium', bars: 2, because: [], surer: null },
  facts: [],
  items: [],
  progress: null,
  overlay: null,
  terms: [],
  downloads: [],
  ask_sage: [],
  upload: null,
  field_check: null,
};

let answer: Record<string, unknown>;
let refuse: { status: number; detail: string } | null;
let sent: { ask: string; body: unknown }[];
const map = { flyTo: vi.fn(), on: vi.fn(), off: vi.fn(), once: vi.fn(), getSource: () => undefined, getLayer: () => undefined };

beforeEach(() => {
  refuse = null;
  sent = [];
  fetchMock.mockImplementation(async (input, init) => {
    const url = String(input);
    if (init?.method && !url.endsWith('/opened')) {
      sent.push({ ask: `${init.method} ${url}`, body: init.body });
      if (refuse) return new Response(JSON.stringify({ detail: refuse.detail }), { status: refuse.status });
    }
    if (init?.method === 'DELETE') answer = { ...answer, documents: [] };
    const body = url.includes('/cards/soil')
      ? answer
      : url.includes('/cards')
        ? DECK
        : { kind: 'soil_report', soil_samples: 3, warnings: [] };
    return new Response(JSON.stringify(body));
  });
});
afterEach(() => {
  unmountAll();
  localStorage.clear();
  vi.clearAllMocks();
});

async function open(extra: Record<string, unknown>) {
  answer = { ...ANSWER, ...extra };
  const layers = [{ id: 'L1', name: 'Hill', type: 'raster' }];
  const nothing = vi.fn();
  mount(
    <MemoryRouter>
      <MayEdit.Provider value>
        <DroneCards map={map as unknown as MLMap} layers={layers} hiddenLayerIDs={[]} historyOpen={false} onAskSage={nothing} />
      </MayEdit.Provider>
    </MemoryRouter>,
  );
  click(await findButton(/What does the soil need\?/));
  await findText('The soil is sour.');
}

describe('the documents a card reads', () => {
  const REPORT = { id: 'd1', label: 'soil.pdf · Lab', detail: '3 soil samples', href: '/api/layer/L1/records/d1' };

  it('are added from the card, which says what was read or why not', async () => {
    await open({ upload: { label: 'Add a soil lab report', href: '/api/layer/L1/records', accept: '.pdf', takes: 'PDF' } });
    const input = await findBy(() => document.querySelector<HTMLInputElement>('input[type="file"]'), 'the file field');
    const picker = vi.fn();
    input.addEventListener('click', picker);
    click(await findButton('Add a soil lab report'));
    expect(picker).toHaveBeenCalledTimes(1);
    const pick = () => {
      Object.defineProperty(input, 'files', { value: [new File(['x'], 'soil.pdf')], configurable: true });
      input.dispatchEvent(new Event('change', { bubbles: true }));
    };
    refuse = { status: 422, detail: 'This file has no page that can be read.' };
    pick();
    await findText('This file has no page that can be read.');
    refuse = null;
    pick(); // the same file again
    await findText('Read 3 soil samples.');
    expect(byText('This file has no page that can be read.')).toBeNull();
    expect(sent.map(({ ask }) => ask)).toEqual(['POST /api/layer/L1/records', 'POST /api/layer/L1/records']);
    expect(((sent[1].body as FormData).get('file') as File).name).toBe('soil.pdf');
  });

  it('are removed only after a second yes, and stay with the reason when the server refuses', async () => {
    await open({ documents: [REPORT] });
    click(await findButton('Remove'));
    await findText(/^Remove this document for good\?/);
    click(await findButton('Keep'));
    await findButton('Remove');
    expect(sent).toEqual([]);

    click(await findButton('Remove'));
    refuse = { status: 403, detail: "You may not change this farm's records." };
    const yes = await findButton('Remove for good');
    click(yes);
    click(yes); // a second tap in the same instant
    await findText("You may not change this farm's records.");
    expect(sent).toHaveLength(1);
    expect(byText('soil.pdf · Lab')).not.toBeNull();

    refuse = null;
    click(await findButton('Remove for good'));
    await vi.waitFor(() => expect(byText('soil.pdf · Lab')).toBeNull());
    expect(sent.map(({ ask }) => ask)).toEqual(['DELETE /api/layer/L1/records/d1', 'DELETE /api/layer/L1/records/d1']);
  });
});

it('what grows in a plot is said from the card, one crop or several, and the plot is gone to on the map', async () => {
  const plot = (number: number) => ({ id: `p${number}`, number, title: `Plot ${number}`, detail: '0.2 ha', lon: 29.5, lat: -2 });
  await open({
    field_check: {
      title: 'What grows here?',
      detail: 'Say what you know.',
      plots: [plot(1), plot(2)],
      options: [
        { id: 'maize', label: 'Maize' },
        { id: 'beans', label: 'Beans' },
      ],
      max_crops: 3,
      href: '/api/layer/L1/plots/{number}/check',
      checked: 1,
    },
  });
  click(await findButton(/^Plot 2/));
  expect(map.flyTo).toHaveBeenCalledWith(expect.objectContaining({ center: [29.5, -2] }));
  const second = () => byText('What grows in Plot 2')?.closest('fieldset') as HTMLElement;
  const press = (name: RegExp) => click([...second().querySelectorAll('button')].find((b) => name.test(b.textContent ?? '')) as Element);
  press(/^Maize/);
  await vi.waitFor(() => expect(second().querySelector('[aria-pressed="true"]')).not.toBeNull());
  press(/Beans/);
  await vi.waitFor(() => expect(second().querySelectorAll('[aria-pressed="true"]')).toHaveLength(2));
  refuse = { status: 409, detail: 'The plots were found again: reload the page.' };
  press(/^Save/);
  await findText('The plots were found again: reload the page.');
  expect(sent).toEqual([{ ask: 'POST /api/layer/L1/plots/2/check', body: '{"crop":"maize","also":["beans"]}' }]);
  expect(allByText(/^What grows in Plot/)).toHaveLength(2); // both are still there to try again
  expect(byButton(/All answers/)).not.toBeNull();
});
