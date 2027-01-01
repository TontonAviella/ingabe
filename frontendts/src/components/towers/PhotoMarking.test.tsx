import { apiFetch } from '@mundi/ee';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { PhotoMarking } from '@/components/towers/PhotoMarking';
import type { Box, Point } from '@/lib/photoView';
import type { PartReview, PartWork, PhotoWork, TowerPart } from '@/lib/towerContract';
import { byButton, byText, click, findButton, findBy, findRole, findText, mount, pointer, unmountAll } from '@/test/dom';
import { type FakePhoto, towerServer } from '@/test/towerServer';

// What a person does by hand on a tower photo: moving and removing boxes, taking an answer back, choosing another way to
// add a part, and leaving with or without saving. Each ends in what the server was sent. (towers.test.tsx has the
// finder, the checks and the questions.)
vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));

const LAYER = 'LtowerAB12';
const photo = (letter: string): FakePhoto => ({
  sha256: letter.repeat(64),
  url: `/api/layer/${LAYER}/photos/${letter.repeat(64)}`,
  filename: `${letter}.JPG`,
  width: 2000,
  height: 1400,
  taken_at: '2026-10-09T10:31:00+02:00',
  lat: null,
  lon: null,
  relative_altitude_m: null,
  gimbal_pitch: null,
  gimbal_yaw: null,
});
const PHOTO = photo('c');
const SHA = PHOTO.sha256;
const DISHES: Box[] = [
  [100, 120, 220, 240],
  [400, 110, 515, 228],
  [700, 130, 812, 245],
];
const FINDS: { box: Box; score: number }[] = [
  { box: [900, 100, 1010, 215], score: 0.61 },
  { box: [1100, 90, 1205, 200], score: 0.33 },
];

let routes: Record<string, (body: unknown) => { status: number; body: unknown }>;
let sent: { method: string; url: string; body: unknown }[];

beforeEach(() => {
  routes = {};
  sent = [];
  vi.mocked(apiFetch).mockImplementation(async (input, init) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
    sent.push({ method, url, body });
    await new Promise((later) => setTimeout(later)); // as a network does: a page that asks for ever still lets the test end
    const answer = routes[`${method} ${url}`]?.(body) ?? { status: 404, body: { detail: 'Not Found' } };
    return new Response(JSON.stringify(answer.body), { status: answer.status, headers: { 'Content-Type': 'application/json' } });
  });
  // A window of 1000 x 700: the 2000 x 1400 photo shows at half size from the top-left corner.
  const box = { x: 0, y: 0, left: 0, top: 0, right: 1000, bottom: 700, width: 1000, height: 700, toJSON: () => ({}) };
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue(box);
});

afterEach(() => {
  unmountAll();
  vi.restoreAllMocks();
  localStorage.clear();
});

const work = (sha = SHA) => `/api/towers/layer/${LAYER}/photos/${sha}`;
const bodies = (method: string, url: string) => sent.filter((c) => c.method === method && c.url === url).map((c) => c.body);

async function photoLoaded() {
  const img = await findBy(() => document.querySelector<HTMLImageElement>('[role="application"] img'), 'the photo');
  Object.defineProperty(img, 'naturalWidth', { value: 2000, configurable: true });
  Object.defineProperty(img, 'naturalHeight', { value: 1400, configurable: true });
  img.dispatchEvent(new Event('load'));
  await vi.waitFor(() => expect(byText('Loading the photo…')).toBeNull());
  return findRole('application');
}

const part = (selector: string) => findBy(() => document.querySelector(selector), selector);
const box = (key: string) => part(`[data-box="${key}"]`);

/** Presses on `from`, moves and lets go, in the photo's own pixels (the screen shows it at half size). */
function drag(from: Element, [x0, y0]: [number, number], [x1, y1]: [number, number]) {
  pointer(from, 'pointerdown', x0 / 2, y0 / 2);
  pointer(from, 'pointermove', x1 / 2, y1 / 2);
  pointer(from, 'pointerup', x1 / 2, y1 / 2);
}
/** The photo goes to each part asked about; this brings the whole of it back, at half size. */
const wholePhoto = async () => click(await findButton('Show the whole photo'));
/** A tap on a box's edge, which chooses it. */
async function choose(key: string) {
  const at = await box(key);
  drag(at, [10, 10], [10, 10]);
  await vi.waitFor(() => expect(document.querySelector(`[data-key="${key}"]`)).not.toBeNull());
}

describe('boxes a person marks', () => {
  function open(finds: typeof FINDS | null) {
    const server = towerServer(LAYER, [PHOTO]);
    Object.assign(routes, server.routes());
    server.setMarks(SHA, { part: 'tower_dish', marks: DISHES, lookalike_marks: [] });
    if (finds) {
      server.startFind(SHA, { part: 'tower_dish' });
      server.finish(SHA, 'tower_dish', finds);
    }
    mount(<PhotoMarking layerId={LAYER} layerName="Mast 12" photos={[PHOTO]} startIndex={0} onClose={vi.fn()} />);
  }

  it('are moved, pulled larger by a corner, and removed, and the finder gets them as they stand', async () => {
    open(null);
    await photoLoaded();

    await choose('m:0');
    drag(await box('m:0'), [150, 150], [250, 200]); // moved 100 right, 50 down
    drag(await part('[data-key="m:0"][data-handle="se"]'), [320, 290], [340, 300]); // and 20 wider, 10 higher
    await choose('m:1');
    click(await findButton('Remove'));
    await findText(/^2 marked/);

    drag(await findRole('application'), [1200, 200], [1300, 320]); // another is drawn in its place
    await findText('3 marked');
    click(await findButton(/Find the rest/));
    await vi.waitFor(() =>
      expect(bodies('PUT', `${work()}/marks`)).toEqual([
        { part: 'tower_dish', marks: [[200, 170, 340, 300], DISHES[2], [1200, 200, 1300, 320]], lookalike_marks: [] },
      ]),
    );
  });

  it('are checked against what the finder suggests: an answer is taken back, a box corrected, one added and removed', async () => {
    open(FINDS);
    await photoLoaded();
    await findText('2 suggestions waiting for your check', 'p');

    click(await findButton('Next to check'));
    click(await findButton('Reject'));
    await findText('1 suggestion waiting for your check', 'p');
    const [first, second] = [...document.querySelectorAll('[data-box^="s:"]')].map((el) => el.getAttribute('data-box') as string).sort();
    drag(await box(first), [0, 0], [0, 0]);
    click(await findButton('Undo'));
    await findText('2 suggestions waiting for your check', 'p');
    click(await findButton('Keep'));

    await wholePhoto();
    await choose(second);
    drag(await box(second), [1150, 150], [1160, 150]);
    await findText('All checked: save your review to count them', 'p');

    // A box drawn by mistake is removed again; the one meant is pulled to its place.
    drag(await findRole('application'), [1400, 900], [1500, 1000]);
    await choose('a:0');
    click(await findButton('Remove'));
    await vi.waitFor(() => expect(document.querySelector('[data-box="a:0"]')).toBeNull());
    drag(await findRole('application'), [1400, 900], [1500, 1000]);
    await choose('a:0');
    drag(await box('a:0'), [1450, 950], [1450, 960]);

    // Looking at the marks again loses nothing of the check.
    click(await findButton('Change marks'));
    click(await findButton('Back to the review'));
    click(await findButton(/Save review/));
    await vi.waitFor(() =>
      expect(bodies('PUT', `${work()}/review`)).toEqual([
        {
          part: 'tower_dish',
          kept: [first.slice(2)],
          rejected: [],
          fixed: [{ id: second.slice(2), box: [1110, 90, 1215, 200] }],
          added: [[1400, 910, 1500, 1010]],
        },
      ]),
    );
    await findText('6 counted by you', 'p');
  });
});

describe('parts the models suggest', () => {
  const SCANNED = [
    { id: 'tower_antenna' as const, label: 'Panel antenna', plural: 'panel antennas', scanned: true },
    { id: 'tower_radio_unit' as const, label: 'Radio unit', plural: 'radio units', scanned: true },
  ];
  const BOLT = { id: 'tower_bolt_missing' as const, label: 'Missing bolt', plural: 'missing bolts', scanned: false };
  const suggested = (count: number): PartWork => ({
    marks: [],
    lookalike_marks: [],
    job: { job_id: 'e'.repeat(64), status: 'done' },
    suggestions: FINDS.slice(0, count).map((f, i) => ({
      id: `s${i + 1}`,
      ...f,
      outline: [
        [
          [f.box[0], f.box[1]],
          [f.box[2], f.box[1]],
          [f.box[2], f.box[3]],
        ],
      ],
    })),
    reviewed: { kept: [], rejected: [], fixed: [], added: [] },
    counted_by_you: null,
    waiting: count,
  });
  /** A scanned photo whose review answers count as the server's do. */
  function serve(parts: PhotoWork['parts'], sha = SHA) {
    routes[`GET ${work(sha)}/work`] = () => ({ status: 200, body: { parts } });
    routes[`PUT ${work(sha)}/review`] = (body) => {
      const { part: id, ...reviewed } = body as { part: TowerPart } & PartReview;
      const old = parts[id] as PartWork;
      const waiting = old.suggestions.length - reviewed.kept.length - reviewed.rejected.length - reviewed.fixed.length;
      const counted = waiting === 0 ? reviewed.kept.length + reviewed.fixed.length + reviewed.added.length : null;
      parts[id] = { ...old, reviewed, waiting, counted_by_you: counted };
      return { status: 200, body: parts[id] };
    };
  }
  const last = () => bodies('PUT', `${work()}/review`).at(-1);
  const empty = { kept: [], rejected: [], fixed: [], added: [] };
  const open = (props: Partial<React.ComponentProps<typeof PhotoMarking>> = {}) =>
    mount(
      <PhotoMarking layerId={LAYER} layerName="Mast 12" photos={[PHOTO]} parts={SCANNED} startIndex={0} onClose={vi.fn()} {...props} />,
    );

  it('an answer given by mistake is taken back, any suggestion can be gone to, and the part is added by drawing its box', async () => {
    serve({ tower_antenna: suggested(2), tower_radio_unit: suggested(0) });
    open();
    const canvas = await photoLoaded();

    await findText('Check 1 of 2', 'span');
    click(await findButton(/^No N$/));
    await vi.waitFor(() => expect(last()).toEqual({ part: 'tower_antenna', ...empty, rejected: ['s1'] }));
    click(await findButton('Undo last'));
    await vi.waitFor(() => expect(last()).toEqual({ part: 'tower_antenna', ...empty }));
    await findText('Check 1 of 2', 'span');

    // The traced shape is wrong: the box is shown instead, and back.
    const shapes = () => document.querySelectorAll('[role="application"] polygon').length;
    const traced = shapes();
    click(await findButton('Outline wrong? Show the box'));
    await vi.waitFor(() => expect(shapes()).toBeLessThan(traced));
    click(await findButton('Show the traced outline'));
    await vi.waitFor(() => expect(shapes()).toBe(traced));

    click(await findButton('Panel antenna 2')); // the second first, by its square, then by its box on the photo
    await vi.waitFor(() => expect(byButton('Panel antenna 2')?.className).toContain('outline-fg'));
    click(await findButton('Panel antenna 1'));
    drag(await box('tower_antenna:s2'), [1150, 150], [1150, 150]);
    await vi.waitFor(() => expect(byButton('Panel antenna 2')?.className).toContain('outline-fg'));
    click(await findButton(/^Yes Y$/));
    await vi.waitFor(() => expect(last()).toEqual({ part: 'tower_antenna', ...empty, kept: ['s2'] }));
    click(await findButton(/^Yes Y$/));
    await findText('Tap a part the model missed', 'h2');

    click(await findButton('Draw a box instead'));
    await findText('Draw a box around it', 'h2');
    await wholePhoto();
    drag(canvas, [200, 400], [300, 500]);
    await vi.waitFor(() => expect(last()).toEqual({ part: 'tower_antenna', ...empty, kept: ['s1', 's2'], added: [[200, 400, 300, 500]] }));
    await choose('a:tower_antenna:0'); // pulled 10 to the right, then not wanted after all
    drag(await box('a:tower_antenna:0'), [250, 450], [260, 450]);
    await vi.waitFor(() => expect(last()).toMatchObject({ added: [[210, 400, 310, 500]] }));
    await choose('a:tower_antenna:0');
    click(await findButton('Remove'));
    await vi.waitFor(() => expect(last()).toEqual({ part: 'tower_antenna', ...empty, kept: ['s1', 's2'] }));
    click(await findButton(/Nothing missed: done/));
    await findText('Counted by you on this photo', 'h2');

    // Looked at again, each answer can still be changed, one after the other.
    click(await findButton('Look again'));
    await findText('Is this a panel antenna?', 'h2');
    await findText('Check 1 of 2', 'span');
    click(await findButton(/^Yes Y$/));
    await findText('Check 2 of 2', 'span');
    click(await findButton(/^No N$/));
    await vi.waitFor(() => expect(last()).toEqual({ part: 'tower_antenna', ...empty, kept: ['s1'], rejected: ['s2'] }));
    await findText('Counted by you on this photo', 'h2');
  });

  /** What a close look counted: a part seen around (x, y), with its outline. */
  const seen = (part: TowerPart, x: number, y: number) => ({
    type: 'seen',
    part,
    point: [x, y],
    confidence: 'high',
    outline: [
      [
        [x - 20, y - 30],
        [x + 20, y - 30],
        [x + 20, y + 30],
      ],
    ],
    box: [x - 20, y - 30, x + 20, y + 30],
    check: null,
  });
  const lookFound = (parts: ReturnType<typeof seen>[]) => {
    const look = { status: 'ready', spent_today_usd: 0, daily_usd: 5, counting: false, result: { worries: [], regions: [], checks: [] } };
    routes[`GET ${work()}/close-look`] = () => ({
      status: 200,
      body: { ...look, counted: { method: 'close-look-count/v1', counts: {}, parts } },
    });
  };
  const saves = () => bodies('PUT', `${work()}/review`).length;
  const quiet = () => new Promise((done) => setTimeout(done, 300));

  it('an answer the server refuses is sent once, and once more when the person is done', async () => {
    serve({ tower_antenna: suggested(1) });
    const save = routes[`PUT ${work()}/review`];
    routes[`PUT ${work()}/review`] = () => ({ status: 403, body: { detail: 'You may not change this map.' } });
    open({ parts: [SCANNED[0]] });
    click(await findButton(/^Yes Y$/));
    await findText('You may not change this map.', 'p');
    await quiet();
    expect(saves()).toBe(1);

    routes[`PUT ${work()}/review`] = save;
    click(await findButton(/Nothing missed: done/));
    await findText('Counted by you on this photo', 'h2');
    expect(saves()).toBe(2);
    expect(last()).toEqual({ part: 'tower_antenna', ...empty, kept: ['s1'] });
  });

  it('an answer given while somebody else changed the photo is kept, and sent again over the newest', async () => {
    const parts = { tower_antenna: suggested(2) };
    serve(parts);
    const save = routes[`PUT ${work()}/review`];
    routes[`PUT ${work()}/review`] = () => {
      routes[`PUT ${work()}/review`] = save;
      parts.tower_antenna = { ...parts.tower_antenna, reviewed: { ...empty, kept: ['s2'] }, waiting: 1 };
      return { status: 409, body: { detail: 'Someone else is saving work on this photo.' } };
    };
    open({ parts: [SCANNED[0]] });
    click(await findButton(/^No N$/));
    await vi.waitFor(() => expect(saves()).toBe(2));
    expect(last()).toEqual({ part: 'tower_antenna', ...empty, rejected: ['s1'] });
    await quiet();
    expect(saves()).toBe(2);
    expect(byText('Someone else is saving work on this photo.')).toBeNull();
  });

  it('a box said to hold two parts and taken back leaves no part behind', async () => {
    serve({ tower_antenna: suggested(2) });
    lookFound([seen('tower_antenna', 930, 150), seen('tower_antenna', 980, 150)]);
    open({ parts: [SCANNED[0]] });
    click(await findButton('Yes, 2 separate'));
    await vi.waitFor(() => expect(last()).toMatchObject({ fixed: [{ id: 's1' }], added: [[960, 120, 1000, 180]] }));
    click(await findButton('Undo last'));
    await vi.waitFor(() => expect(last()).toEqual({ part: 'tower_antenna', ...empty }));
  });

  it('a part added by a tap keeps its own shape when another is removed, and loses it when it is moved', async () => {
    serve({ tower_antenna: suggested(0), tower_radio_unit: suggested(0) });
    routes[`POST ${work()}/trace`] = (body) => {
      const { x, y } = body as { x: number; y: number };
      const { outline: polygons, box: around } = seen('tower_antenna', x, y);
      return { status: 200, body: { polygons, box: around } };
    };
    open();
    const canvas = await photoLoaded();
    const shapes = () => [...document.querySelectorAll('[role="application"] g > polygon')].map((p) => p.getAttribute('points'));
    await findText('Tap a part the model missed', 'h2');
    for (const at of [
      [600, 400],
      [1200, 800],
    ] as Point[]) {
      drag(canvas, at, at);
      click(await findButton(/Keep it/));
      await vi.waitFor(() => expect(byButton(/Keep it/)).toBeNull());
    }
    await vi.waitFor(() => expect(last()).toMatchObject({ added: [{}, {}] }));
    await choose('a:tower_antenna:0');
    click(await findButton('Remove'));
    await vi.waitFor(() => expect(shapes()).toEqual(['1180,770 1220,770 1220,830']));
    await choose('a:tower_antenna:0');
    drag(await box('a:tower_antenna:0'), [1200, 800], [1300, 800]);
    await vi.waitFor(() => expect(last()).toMatchObject({ added: [[1280, 770, 1320, 830]] }));
    expect(shapes()).toEqual([]);
  });

  it('a traced shape that is wrong is drawn instead, and the server is told only what was kept', async () => {
    serve({ tower_antenna: suggested(0), tower_radio_unit: suggested(0) });
    const polygons = [
      [
        [580, 370],
        [620, 370],
        [620, 430],
      ],
    ];
    routes[`POST ${work()}/trace`] = () => ({ status: 200, body: { polygons, box: [580, 370, 620, 430] } });
    open();
    const canvas = await photoLoaded();
    await findText('Tap a part the model missed', 'h2');
    drag(canvas, [600, 400], [600, 400]);
    click(await findButton('Wrong shape: draw a box'));
    await findText('Draw a box around it', 'h2');
    drag(canvas, [560, 360], [640, 460]);
    await vi.waitFor(() =>
      expect(bodies('PUT', `${work()}/review`)).toEqual([{ part: 'tower_antenna', ...empty, added: [[560, 360, 640, 460]] }]),
    );
  });

  it('a part only a close look saw is refused once and for all, and the rest can be skipped', async () => {
    lookFound([1600, 1200, 800].map((x) => seen('tower_radio_unit', x, 800)));
    const parts = { tower_antenna: suggested(0), tower_radio_unit: suggested(0) };
    serve(parts);
    open();
    await findText('Missed by the model · 1 of 3', 'span');
    click(await findButton(/^No N$/));
    await findText('Missed by the model · 1 of 2', 'span');
    unmountAll();
    open(); // opened again: the one refused is not asked about a second time
    await findText('Missed by the model · 1 of 2', 'span');
    click(await findButton('Skip the rest'));
    await findText('Tap a part the model missed', 'h2');
    expect(bodies('PUT', `${work()}/review`)).toEqual([]);
  });

  it('a question about damage offers to mark a bolt, with what is new marked as new', async () => {
    serve({ tower_bolt_missing: { ...suggested(0), job: null } });
    const question = {
      id: 'defects',
      question: 'Is anything loose or broken?',
      status: 'cant_tell',
      status_label: 'Look closer',
      new: true,
    };
    routes[`GET ${work()}/questions?audience=owner`] = () => ({
      status: 200,
      body: { summary: '', questions: [{ ...question, on_photo: 'A close-up.', needs: null, lights: 'defects' }] },
    });
    open({ parts: [BOLT] });
    click(await findButton(/^New\s*Is anything loose or broken\?/));
    click(await findButton('Mark a missing bolt on this photo'));
    await findText('Mark missing bolts', 'h2');
  });

  it('leaving asks first while a mark is not saved, and goes at once when nothing is lost', async () => {
    const other = photo('d');
    for (const { sha256 } of [PHOTO, other]) serve({ tower_bolt_missing: { ...suggested(0), job: null } }, sha256);
    const onClose = vi.fn();
    const ask = vi.spyOn(window, 'confirm').mockReturnValue(false);
    open({ parts: [BOLT], photos: [PHOTO, other], onClose });
    const canvas = await photoLoaded();
    await findText(/^0 marked/);

    click(await findButton('Next photo'));
    await findText(/^Photo 2 of 2/);
    click(await findButton('Previous photo'));
    await findText(/^Photo 1 of 2/);
    expect(ask).not.toHaveBeenCalled();

    await photoLoaded();
    drag(document.querySelector('[role="application"]') ?? canvas, [200, 400], [300, 500]);
    await findText(/^1 marked/);
    click(await findButton('Next photo'));
    click(await findButton('Close the photo screen'));
    document.activeElement?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    await vi.waitFor(() => expect(ask).toHaveBeenCalledTimes(3));
    expect(byText(/^Photo 1 of 2/)).not.toBeNull();
    expect(byText(/^1 marked/)).not.toBeNull();
    expect(onClose).not.toHaveBeenCalled();

    ask.mockReturnValue(true);
    click(await findButton('Close the photo screen'));
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(byButton('Close the photo screen')).not.toBeNull(); // the screen that opened it takes it away
  });
});
