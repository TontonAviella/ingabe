import { apiFetch } from '@mundi/ee';
import type { Map as MLMap } from 'maplibre-gl';
import { useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AnswerBody } from '@/components/CardAnswer';
import type { SageLink } from '@/components/SageReply';
import { PhotoMarking } from '@/components/towers/PhotoMarking';
import { TowerCards } from '@/components/towers/TowerCards';
import type { CardAnswerCore } from '@/lib/cardAnswer';
import type { Box } from '@/lib/photoView';
import type { PartReview, PartWork, PhotoWork, TowerPart } from '@/lib/towerContract';
import type { MapLayer } from '@/lib/types';
import { allByText, byButton, byText, click, findButton, findBy, findRole, findText, mount, pointer, unmountAll } from '@/test/dom';
import { type FakePhoto, towerServer } from '@/test/towerServer';

// The server is a fake of the tower API whose rules are copied from the real backend code (src/test/towerServer.ts);
// a test replaces one route only to answer a refusal, in the real server's words.
vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));
const fetchMock = vi.mocked(apiFetch);

const LAYER = 'LtowerAB12';
const SHA = 'c'.repeat(64);
const PHOTO: FakePhoto = {
  sha256: SHA,
  url: `/api/layer/${LAYER}/photos/${SHA}`,
  filename: 'DJI_0001.JPG',
  width: 2000,
  height: 1400,
  taken_at: '2026-10-09T10:31:00+02:00',
  lat: -1.9441,
  lon: 30.0619,
  relative_altitude_m: 42.3,
  gimbal_pitch: -12.5,
  gimbal_yaw: 88,
};
const D: Box[] = [
  [100, 120, 220, 240],
  [400, 110, 515, 228],
  [700, 130, 812, 245],
];
const ANTENNA: Box = [1500, 300, 1530, 520];
const FINDS = [
  { box: [900, 100, 1010, 215] as Box, score: 0.61 },
  { box: [1100, 90, 1205, 200] as Box, score: 0.33 },
  { box: [40, 40, 60, 60] as Box, score: 0.02 },
];

type Handler = (body: unknown) => { status: number; body: unknown };
let routes: Record<string, Handler>;
let calls: { method: string; url: string; body: unknown }[];

function json(status: number, body: unknown) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

// A viewport of 1000 x 700 CSS pixels: the 2000 x 1400 photo fits at half size from the top-left corner.
function viewport() {
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
    x: 0,
    y: 0,
    left: 0,
    top: 0,
    right: 1000,
    bottom: 700,
    width: 1000,
    height: 700,
    toJSON: () => ({}),
  });
}

beforeEach(() => {
  routes = {};
  calls = [];
  fetchMock.mockImplementation(async (input, init) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
    calls.push({ method, url, body });
    const handler = routes[`${method} ${url}`];
    if (!handler) return json(404, { detail: `No route ${method} ${url}` });
    const answer = handler(body);
    return json(answer.status, answer.body);
  });
});

afterEach(() => {
  unmountAll();
  fetchMock.mockReset();
  vi.restoreAllMocks();
});

const photoUrl = (sha: string) => `/api/towers/layer/${LAYER}/photos/${sha}`;
const WORK = `${photoUrl(SHA)}/work`;
const MARKS = `${photoUrl(SHA)}/marks`;
const FIND = `${photoUrl(SHA)}/find`;
const REVIEW = `${photoUrl(SHA)}/review`;

/** The fake server with these photos, its routes answering the screens' requests. */
function serve(photos: FakePhoto[] = [PHOTO]) {
  const server = towerServer(LAYER, photos);
  Object.assign(routes, server.routes());
  return server;
}

/** A part marked, found and finished on the server, as a person and the finder's worker would have left it. */
function found(server: ReturnType<typeof towerServer>, sha: string, finds: typeof FINDS) {
  server.setMarks(sha, { part: 'tower_dish', marks: D, lookalike_marks: [] });
  server.startFind(sha, { part: 'tower_dish' });
  server.finish(sha, 'tower_dish', finds);
}

function openScreen(photos: FakePhoto[] = [PHOTO]) {
  mount(<PhotoMarking layerId={LAYER} layerName="Mast 12" photos={photos} startIndex={0} onClose={vi.fn()} />);
}

/** Lets the photo load at its full 2000 x 1400 size and returns the canvas to draw on. */
async function loadedCanvas() {
  const img = await findBy(() => document.querySelector<HTMLImageElement>('[role="application"] img'), 'the photo');
  Object.defineProperty(img, 'naturalWidth', { value: 2000 });
  Object.defineProperty(img, 'naturalHeight', { value: 1400 });
  img.dispatchEvent(new Event('load'));
  const canvas = await findRole('application');
  await vi.waitFor(() => expect(byText('Loading the photo…')).toBeNull());
  return canvas;
}

function draw(canvas: HTMLElement, from: [number, number], to: [number, number]) {
  pointer(canvas, 'pointerdown', ...from);
  pointer(canvas, 'pointermove', ...to);
  pointer(canvas, 'pointerup', ...to);
}

function called(method: string, url: string) {
  return calls.find((c) => c.method === method && c.url === url);
}

describe('marking screen: finding the rest', () => {
  it("sends only the part's own marks, and shows the server's 422 reason word for word", async () => {
    const reason =
      'the marked dishes are about 12 px wide as the finder reads them (19 px in this 2000 px picture, read at 1280 px); dishes were measured only from 17 px wide, so this picture is outside the measurement';
    const server = serve();
    server.setMarks(SHA, { part: 'tower_dish', marks: D, lookalike_marks: [] });
    server.setMarks(SHA, { part: 'tower_antenna', marks: [ANTENNA], lookalike_marks: [] });
    routes[`POST ${FIND}`] = () => ({ status: 422, body: { detail: reason } });
    openScreen();

    await findText('3 marked');
    click(await findButton(/Find the rest/));

    expect((await findRole('alert')).textContent).toBe(reason);
    // The real server refuses look-alikes for dishes (422): the antenna is not sent along, the server picks them.
    expect(called('PUT', MARKS)?.body).toEqual({ part: 'tower_dish', marks: D, lookalike_marks: [] });
    expect(called('POST', FIND)?.body).toEqual({ part: 'tower_dish' });
  });

  it("shows the finder line's own words when it is full", async () => {
    const server = serve();
    server.setMarks(SHA, { part: 'tower_dish', marks: D, lookalike_marks: [] });
    const full = 'you already have 3 finder jobs waiting or running; start another when one is done';
    routes[`POST ${FIND}`] = () => ({ status: 429, body: { detail: full } });
    openScreen();
    await findText('3 marked');
    click(await findButton(/Find the rest/));
    expect((await findRole('alert')).textContent).toBe(full);
  });

  it('asks for at least 3 marks before finding the rest', async () => {
    serve().setMarks(SHA, { part: 'tower_dish', marks: D.slice(0, 2), lookalike_marks: [] });
    openScreen();
    await findText('2 marked · 1 more to find the rest');
    expect(byButton(/Find the rest/)).toBeDisabled();
  });

  it('draws a mark with the pointer, in the original photo pixels, then waits for the find', async () => {
    viewport();
    const server = serve();
    server.setMarks(SHA, { part: 'tower_dish', marks: D.slice(0, 2), lookalike_marks: [] });
    openScreen();
    await findText(/^2 marked/);

    const canvas = await loadedCanvas();
    draw(canvas, [600, 100], [650, 160]);
    await findText('3 marked');

    // A tap is not a box.
    pointer(canvas, 'pointerdown', 300, 300);
    pointer(canvas, 'pointerup', 302, 303);

    click(await findButton(/Find the rest/));
    await findText('Waiting in line for the finder…', 'p');
    expect(server.work(SHA).parts.tower_dish?.marks).toEqual([D[0], D[1], [1200, 200, 1300, 320]]);
    expect(byButton(/Find the rest/)).toBeDisabled();
  });

  it("saves another part's unsaved marks before a find, so the server can give them as look-alikes", async () => {
    viewport();
    const server = serve();
    server.setMarks(SHA, { part: 'tower_antenna', marks: D, lookalike_marks: [] });
    openScreen();
    const canvas = await loadedCanvas();

    // A radio unit drawn but not saved, then a find of the antennas.
    click(await findButton(/^Radio unit/));
    await findText('0 marked · 3 more to find the rest');
    draw(canvas, [750, 150], [765, 190]);
    await findText(/^1 marked/);
    click(await findButton(/^Panel antenna/));
    click(await findButton(/Find the rest/));
    await findText('Waiting in line for the finder…', 'p');

    expect(
      calls
        .filter((c) => c.method !== 'GET' && !c.url.endsWith('/close-look'))
        .map((c) => [c.method, c.url, (c.body as { part: string }).part]),
    ).toEqual([
      ['PUT', MARKS, 'tower_radio_unit'],
      ['PUT', MARKS, 'tower_antenna'],
      ['POST', FIND, 'tower_antenna'],
    ]);
    for (const c of calls.filter((x) => x.method === 'PUT')) expect((c.body as { lookalike_marks: Box[] }).lookalike_marks).toEqual([]);
    expect(server.work(SHA).parts.tower_antenna?.lookalike_marks).toEqual([[1500, 300, 1530, 380]]);
  });
});

describe('marking screen: checking suggestions', () => {
  it("says only how many wait until the check is saved, then shows the server's count", async () => {
    viewport();
    // Not the real server on purpose: this one also sends a count while suggestions wait, and the screen must not
    // show it. Its review answer counts as the real one does (3 marks + 2 kept).
    const waiting: PartWork = {
      marks: D,
      lookalike_marks: [],
      job: { job_id: 'f'.repeat(64), status: 'done' },
      suggestions: FINDS.map((f, i) => ({ id: `s${i + 1}`, ...f })),
      reviewed: { kept: [], rejected: [], fixed: [], added: [] },
      counted_by_you: 9,
      waiting: 3,
    };
    const empty = { ...waiting, marks: [], job: null, suggestions: [], counted_by_you: null, waiting: 0 };
    const work: PhotoWork = { parts: { tower_dish: waiting, tower_antenna: empty, tower_radio_unit: empty } };
    routes[`GET ${WORK}`] = () => ({ status: 200, body: work });
    routes[`PUT ${REVIEW}`] = (body) => {
      const { part: _part, ...reviewed } = body as { part: string } & PartWork['reviewed'];
      return { status: 200, body: { ...waiting, reviewed, waiting: 0, counted_by_you: 5 } };
    };
    openScreen();

    await findText('3 suggestions waiting for your check', 'p');
    expect(byText(/counted by you/)).toBeNull();
    for (const line of allByText(/waiting for your check/)) expect(line.textContent).not.toMatch(/\b9\b/);

    click(await findButton('Next to check'));
    click(await findButton('Keep'));
    await findText('2 suggestions waiting for your check', 'p');
    click(await findButton('Reject'));
    await findText('1 suggestion waiting for your check', 'p');
    click(await findButton('Keep'));
    await findText('All checked: save your review to count them', 'p');
    expect(byText(/counted by you/)).toBeNull();

    click(await findButton(/Save review/));
    await findText('5 counted by you', 'p');
    expect(called('PUT', REVIEW)?.body).toEqual({ part: 'tower_dish', kept: ['s1', 's3'], rejected: ['s2'], fixed: [], added: [] });
  });

  it("shows the server's words when the suggestions changed under the check", async () => {
    viewport();
    const server = serve();
    found(server, SHA, FINDS);
    openScreen();
    await findText('3 suggestions waiting for your check', 'p');
    // Someone else changes the marks and finds again: the suggestions on this screen are no longer the server's.
    server.setMarks(SHA, { part: 'tower_dish', marks: D.slice(0, 2), lookalike_marks: [] });
    server.startFind(SHA, { part: 'tower_dish' });
    server.finish(SHA, 'tower_dish', FINDS.slice(0, 1));
    click(await findButton('Next to check'));
    click(await findButton('Reject'));
    click(await findButton(/Save review/));
    expect((await findRole('alert')).textContent).toBe(
      "000000000001-1 is not one of this photo's suggestions for dishes (the suggestions change when the marks do)",
    );
  });

  it('a finder that found no more still opens the review, and saving it gives the count', async () => {
    viewport();
    const server = serve();
    found(server, SHA, []);
    openScreen();

    await findText('The finder found no more: save your review to count them', 'p');
    expect(byText(/The finder found no more microwave dishes\. Draw a box around any it missed/)).not.toBeNull();
    expect(byButton(/Find the rest/)).toBeNull();
    const save = await findButton(/Save review/);
    expect(save).not.toBeDisabled();

    click(save);
    await findText('3 counted by you', 'p');
    expect(called('PUT', REVIEW)?.body).toEqual({ part: 'tower_dish', kept: [], rejected: [], fixed: [], added: [] });
    expect(server.work(SHA).parts.tower_dish?.counted_by_you).toBe(3);
    expect(byButton(/Save review/)).toBeDisabled();
  });

  it('a finder that found no more takes the ones it missed, drawn on the photo', async () => {
    viewport();
    const server = serve();
    found(server, SHA, []);
    openScreen();
    await findText('The finder found no more: save your review to count them', 'p');

    draw(await loadedCanvas(), [600, 100], [650, 160]);
    await findText('All checked: save your review to count them', 'p');
    click(await findButton(/Save review/));
    await findText('4 counted by you', 'p');
    expect(called('PUT', REVIEW)?.body).toEqual({ part: 'tower_dish', kept: [], rejected: [], fixed: [], added: [[1200, 200, 1300, 320]] });
  });
});

describe('photo screen: parts the trained models scan', () => {
  const SCANNED = [
    { id: 'tower_dish' as const, label: 'Microwave dish', plural: 'microwave dishes', scanned: true },
    { id: 'tower_antenna' as const, label: 'Panel antenna', plural: 'panel antennas', scanned: true },
    { id: 'tower_radio_unit' as const, label: 'Radio unit', plural: 'radio units', scanned: true },
  ];
  const none: PartWork = {
    marks: [],
    lookalike_marks: [],
    job: null,
    suggestions: [],
    reviewed: { kept: [], rejected: [], fixed: [], added: [] },
    counted_by_you: null,
    waiting: 0,
  };
  const found = (n: number, letter = 'e'): PartWork => ({
    ...none,
    job: { job_id: letter.repeat(64), status: 'done' },
    suggestions: FINDS.slice(0, n).map((f, i) => ({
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
    waiting: n,
  });

  /** One scanned photo; its review answers as the real server counts (kept + fixed + added, once nothing waits). */
  function scannedServer(work: PhotoWork) {
    routes[`GET ${WORK}`] = () => ({ status: 200, body: work });
    routes[`PUT ${REVIEW}`] = (body) => {
      const { part, ...reviewed } = body as { part: TowerPart } & PartReview;
      const old = work.parts[part] as PartWork;
      const decided = new Set([...reviewed.kept, ...reviewed.rejected, ...reviewed.fixed.map((f) => f.id)]);
      const waiting = old.suggestions.filter((sg) => !decided.has(sg.id)).length;
      const counted = waiting === 0 ? reviewed.kept.length + reviewed.fixed.length + reviewed.added.length : null;
      const next: PartWork = { ...old, reviewed, waiting, counted_by_you: counted };
      work.parts[part] = next;
      return { status: 200, body: next };
    };
  }
  const reviews = () => calls.filter((c) => c.method === 'PUT' && c.url === REVIEW).map((c) => c.body);
  const open = (scanning = false) =>
    mount(
      <PhotoMarking
        layerId={LAYER}
        layerName="Mast 12"
        photos={[PHOTO]}
        parts={SCANNED}
        scanning={scanning}
        startIndex={0}
        onClose={vi.fn()}
      />,
    );

  it('asks about each suggestion zoomed in, keeps each answer as it is given, then shows what you counted', async () => {
    viewport();
    const work: PhotoWork = { parts: { tower_dish: found(0), tower_antenna: found(2), tower_radio_unit: found(1, 'd') } };
    scannedServer(work);
    open(); // no questions here (404): the photo opens on the check

    await findText(/The model suggests 2 panel antennas and 1 radio unit here, and is not sure of any microwave dish/, 'p');
    await findText('Is this a panel antenna?', 'h2');
    expect(byText('Check 1 of 3', 'span')).not.toBeNull();
    expect(byButton(/Find the rest/)).toBeNull();
    expect(byText(/Draw a box around at least/)).toBeNull();

    click(await findButton(/^Yes Y$/));
    await vi.waitFor(() => expect(reviews()[0]).toEqual({ part: 'tower_antenna', kept: ['s1'], rejected: [], fixed: [], added: [] }));
    await findText('Check 2 of 3', 'span');
    click(await findButton(/^No N$/));
    await findText('Is this a radio unit?', 'h2');
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'y' }));
    await findText('Tap a part the model missed', 'h2');
    await vi.waitFor(() =>
      expect(reviews()).toContainEqual({ part: 'tower_antenna', kept: ['s1'], rejected: ['s2'], fixed: [], added: [] }),
    );
    expect(reviews()).toContainEqual({ part: 'tower_radio_unit', kept: ['s1'], rejected: [], fixed: [], added: [] });

    click(await findButton(/Nothing missed: done/));
    await findText('Counted by you on this photo', 'h2');
    // The model found no dish: that part is counted once its (empty) review is saved, as the server rules.
    expect(reviews()).toContainEqual({ part: 'tower_dish', kept: [], rejected: [], fixed: [], added: [] });
    expect([
      work.parts.tower_dish?.counted_by_you,
      work.parts.tower_antenna?.counted_by_you,
      work.parts.tower_radio_unit?.counted_by_you,
    ]).toEqual([0, 1, 1]);
  });

  it('a part the model missed is tapped, its traced outline shown first, then kept as an added box', async () => {
    viewport();
    const work: PhotoWork = { parts: { tower_dish: found(0), tower_antenna: found(0), tower_radio_unit: found(0, 'd') } };
    scannedServer(work);
    const TRACE = `${photoUrl(SHA)}/trace`;
    routes[`POST ${TRACE}`] = (body) => {
      const { x, y } = body as { x: number; y: number };
      if (x > 1500)
        return { status: 422, body: { detail: 'Nothing was traced there. Tap the middle of the part, or draw a box around it.' } };
      return {
        status: 200,
        body: {
          polygons: [
            [
              [x - 20, y - 30],
              [x + 20, y - 30],
              [x + 20, y + 30],
            ],
          ],
          box: [x - 20, y - 30, x + 20, y + 30],
        },
      };
    };
    open();
    await findText('Tap a part the model missed', 'h2');
    click(await findButton(/Panel antenna/));
    const canvas = await loadedCanvas();
    pointer(canvas, 'pointerdown', 300, 200);
    pointer(canvas, 'pointerup', 300, 200);
    await findText(/Is the white outline the panel antenna\?/);
    expect(called('POST', TRACE)?.body).toEqual({ x: 600, y: 400 });
    click(await findButton(/Keep it/));
    await vi.waitFor(() =>
      expect(reviews()).toContainEqual({ part: 'tower_antenna', kept: [], rejected: [], fixed: [], added: [[580, 370, 620, 430]] }),
    );

    pointer(canvas, 'pointerdown', 900, 100);
    pointer(canvas, 'pointerup', 900, 100);
    expect((await findRole('alert')).textContent).toBe('Nothing was traced there. Tap the middle of the part, or draw a box around it.');

    click(await findButton(/Done with this photo/));
    await findText('Counted by you on this photo', 'h2');
    expect(work.parts.tower_antenna?.counted_by_you).toBe(1);
  });

  it('a photo the scan could not look at offers one mark and a find', async () => {
    viewport();
    scannedServer({ parts: { tower_dish: none, tower_antenna: none, tower_radio_unit: none } });
    open();
    await findText(/This photo was not scanned for microwave dishes or panel antennas or radio units/, 'p');
    click(await findButton(/Mark a microwave dish/));
    await findText('0 marked · 1 more to find the rest', 'span');
  });

  it('opens on the questions, says what this photo tells, lights a question up and answers it for the reader', async () => {
    viewport();
    scannedServer({ parts: { tower_dish: found(0), tower_antenna: found(1), tower_radio_unit: found(0, 'd') } });
    const question = (
      id: string,
      q: string,
      status: string,
      label: string,
      onPhoto: string,
      needs: string | null,
      lights: string | null,
    ) => ({
      id,
      question: q,
      status,
      status_label: label,
      on_photo: onPhoto,
      needs,
      lights,
    });
    const asked = (audience: string) => ({
      summary: audience === 'owner' ? 'This photo can answer: what is on the tower.' : 'For the technician: what is on the tower.',
      questions: [
        question(
          'equipment',
          'What is on the tower?',
          'needs_check',
          'Needs your check',
          '1 suggestion to check on this photo.',
          null,
          'equipment',
        ),
        question(
          'obstruction_light',
          'Is the obstruction light working?',
          'needs_flight',
          'Needs night photos',
          'Taken at 10:31, in daylight: the light can only be judged on photos taken at dusk or night.',
          'Photos of the top of the tower taken at dusk or at night.',
          null,
        ),
      ],
    });
    routes[`GET ${photoUrl(SHA)}/questions?audience=owner`] = () => ({ status: 200, body: asked('owner') });
    routes[`GET ${photoUrl(SHA)}/questions?audience=technician`] = () => ({ status: 200, body: asked('technician') });
    routes[`GET /api/towers/layer/${LAYER}/cards/obstruction_light?audience=owner`] = () => ({
      status: 200,
      body: {
        id: 'obstruction_light',
        title: 'Is the obstruction light working?',
        status: 'needs_flight',
        preview: '',
        what: 'Not answered yet.',
        why: 'It is a legal requirement and keeps aircraft clear of the tower.',
        todo: 'What it needs: photos taken at dusk.',
        how_sure: { level: 'low', label: 'Low', bars: 1, because: ['Not measured yet'], surer: null },
        facts: [],
        items: [],
        progress: null,
      },
    });
    routes[`GET ${photoUrl(SHA)}/close-look`] = () => ({
      status: 200,
      body: {
        status: 'ready',
        spent_today_usd: 0.3,
        daily_usd: 10,
        result: {
          worries: [
            {
              id: 'obstruction_light',
              can_see: 'no',
              answer: 'The top of the tower is out of frame.',
              confidence: 'high',
              needs: 'a photo of the top at dusk',
            },
          ],
          regions: [
            {
              n: 1,
              name: 'Top mount',
              why: 'where the light sits',
              box: [100, 100, 400, 300],
              what_is_shown: 'the top mount',
              findings: [{ kind: 'loose jumper cables', where: 'below the radio', can_see: 'yes', confidence: 'medium', flag: true }],
              cannot_judge: [],
            },
          ],
          checks: [
            {
              suggestion_id: 's1',
              part: 'tower_antenna',
              really: 'a fibre splice closure, not an antenna',
              agrees: 'no',
              damage: 'none seen',
              confidence: 'medium',
            },
          ],
        },
      },
    });
    open();

    await findText(/Taken at 10:31, in daylight/);
    // The panel says what the photo shows; no summary line is laid over the photo (simplicity pass, 2026-11-02).
    expect(byText('This photo can answer: what is on the tower.')).toBeNull();
    expect(byText('Needs night photos')).not.toBeNull();
    click(await findButton(/Is the obstruction light working\?/));
    await findText('On this photo', 'h3');
    await findText('It is a legal requirement and keeps aircraft clear of the tower.', 'p');
    expect(byText('Photos of the top of the tower taken at dusk or at night.', 'p')).not.toBeNull();
    // The close look of this photo: what it saw for this worry, and its close-ups with what to check.
    await findText('A close look at this photo', 'h3');
    expect(byText(/The top of the tower is out of frame\./, 'p')).not.toBeNull();
    expect(byText(/Check:\s*loose jumper cables/, 'li')).not.toBeNull();

    click(await findButton('Technician'));
    await vi.waitFor(() => expect(called('GET', `${photoUrl(SHA)}/questions?audience=technician`)).toBeDefined());
    click(await findButton(/All answers/));
    click(await findButton(/What is on the tower\?/));
    await findText('Is this a panel antenna?', 'h2');
    await findText(/A close look: a fibre splice closure, not an antenna/, 'p');
  });

  it("keeps a box's several parts as separate, then asks about the parts the model missed, counting only what is kept", async () => {
    viewport();
    const work: PhotoWork = { parts: { tower_dish: found(0), tower_antenna: found(1), tower_radio_unit: found(0, 'd') } };
    scannedServer(work);
    const square = ([x0, y0, x1, y1]: Box) => [
      [
        [x0, y0],
        [x1, y0],
        [x1, y1],
        [x0, y1],
      ],
    ];
    const part = (type: string, tower: TowerPart, point: [number, number], box: Box, check: string | null = null) => ({
      type,
      part: tower,
      point,
      confidence: 'high',
      outline: check ? [] : square(box),
      box,
      check,
    });
    const look = {
      status: 'ready',
      spent_today_usd: 0.4,
      daily_usd: 5,
      result: { worries: [], regions: [], checks: [] },
      counting: false,
      counted: {
        method: 'close-look-count/v1',
        // Two antennas inside the model's one box [900, 100, 1010, 215]; a radio unit and an antenna it missed.
        parts: [
          part('panel_antenna', 'tower_antenna', [930, 150], [910, 105, 950, 210]),
          part('panel_antenna', 'tower_antenna', [980, 150], [960, 105, 1005, 210]),
          part('radio_unit', 'tower_radio_unit', [1600, 800], [1580, 770, 1620, 830]),
          part('panel_antenna', 'tower_antenna', [300, 1000], [285, 985, 315, 1015], 'the outline is ragged (steel or ground)'),
        ],
        counts: {},
      },
    };
    routes[`POST ${photoUrl(SHA)}/close-look`] = () => ({ status: 200, body: look });
    routes[`GET ${photoUrl(SHA)}/close-look`] = () => ({ status: 200, body: look });
    open();
    const canvas = await loadedCanvas();

    await findText('Is this a panel antenna?', 'h2');
    await findText(/A close look sees 2 panel antennas in this box\./, 'b');
    click(await findButton('Yes, 2 separate'));
    // The box becomes the larger of the two outlined antennas; the other is added as its own.
    await vi.waitFor(() =>
      expect(reviews()).toContainEqual({
        part: 'tower_antenna',
        kept: [],
        rejected: [],
        fixed: [{ id: 's1', box: [960, 105, 1005, 210] }],
        added: [[910, 105, 950, 210]],
      }),
    );

    await findText('Missed by the model · 1 of 2', 'span');
    await findText('Is this a radio unit?', 'h2');
    expect(byText(/A close look found and outlined it; the model did not suggest it\./, 'p')).not.toBeNull();
    click(await findButton(/^Yes Y$/));
    await vi.waitFor(() =>
      expect(reviews()).toContainEqual({ part: 'tower_radio_unit', kept: [], rejected: [], fixed: [], added: [[1580, 770, 1620, 830]] }),
    );

    // Without an outline it is not added as it is: the person draws its box.
    await findText('Is this a panel antenna?', 'h2');
    expect(byText(/its outline was not kept \(the outline is ragged \(steel or ground\)\)/, 'p')).not.toBeNull();
    click(await findButton(/Yes: draw its box/));
    await findText('Drag a box around the panel antenna on the photo.', 'p');
    // The photo is centred on the part at half size: photo (200, 900)-(400, 1100) is (450, 300)-(550, 400) on screen.
    draw(canvas, [450, 300], [550, 400]);
    await vi.waitFor(() =>
      expect(reviews()).toContainEqual({
        part: 'tower_antenna',
        kept: [],
        rejected: [],
        fixed: [{ id: 's1', box: [960, 105, 1005, 210] }],
        added: [
          [910, 105, 950, 210],
          [200, 900, 400, 1100],
        ],
      }),
    );

    await findText('Tap a part the model missed', 'h2');
    expect(byText(/A close look: 2 panel antennas and 1 radio unit outlined, 1 panel antenna to check\./, 'p')).not.toBeNull();
    click(await findButton(/Done with this photo/));
    await findText('Counted by you on this photo', 'h2');
    expect([work.parts.tower_antenna?.counted_by_you, work.parts.tower_radio_unit?.counted_by_you]).toEqual([3, 1]);
  });
});

describe('next photo to check', () => {
  const second: FakePhoto = {
    ...PHOTO,
    sha256: 'd'.repeat(64),
    url: `/api/layer/${LAYER}/photos/${'d'.repeat(64)}`,
    filename: 'DJI_0002.JPG',
  };

  it("goes to the photo the server lists, and says the server's words when it is the only one", async () => {
    const server = serve([PHOTO, second]);
    found(server, SHA, []);
    server.setReview(SHA, { part: 'tower_dish', kept: [], rejected: [], fixed: [], added: [] });
    found(server, second.sha256, FINDS);
    openScreen([PHOTO, second]);

    await findText(/^Photo 1 of 2/);
    click(await findButton('Next photo to check'));
    await findText(/^Photo 2 of 2/);
    click(await findButton('Next photo to check'));
    await findText('This is the only photo left to check: 3 suggestions waiting for you.');
    expect(byText(/^Photo 2 of 2/)).not.toBeNull();
  });
});

describe('tower cards panel', () => {
  const layers: MapLayer[] = [{ id: LAYER, name: 'Mast 12', type: 'vector', metadata: { original_format: 'photo_zip' } }];
  const CARDS = `/api/towers/layer/${LAYER}/cards`;
  const PHOTOS = `/api/towers/layer/${LAYER}/photos`;
  const panel = (list: MapLayer[], map: MLMap | null = null) => (
    <TowerCards map={map} layers={list} hiddenLayerIDs={[]} historyOpen={false} onAskSage={vi.fn()} />
  );
  const second: FakePhoto = {
    ...PHOTO,
    sha256: 'd'.repeat(64),
    url: `/api/layer/${LAYER}/photos/${'d'.repeat(64)}`,
    filename: 'DJI_0002.JPG',
  };

  it('shows nothing when the server has no towers here (404)', async () => {
    routes[`GET ${CARDS}?audience=owner`] = () => ({ status: 404, body: { detail: 'Not Found' } });
    routes[`GET ${PHOTOS}`] = () => ({ status: 404, body: { detail: 'Not Found' } });
    const host = mount(panel(layers));
    await vi.waitFor(() => expect(calls.length).toBe(3)); // the cards, the photos, the reader's saved role
    await vi.waitFor(() => expect(host).toBeEmptyDOMElement());
  });

  it('shows nothing while the server has not answered, nor when the request fails', async () => {
    fetchMock.mockImplementation(
      () =>
        new Promise<Response>(() => {
          // never answers
        }),
    );
    const waiting = mount(panel(layers));
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
    expect(waiting).toBeEmptyDOMElement();
    unmountAll();
    fetchMock.mockReset();
    fetchMock.mockImplementation(async () => json(502, { detail: 'Bad Gateway' }));
    const failed = mount(panel(layers));
    await vi.waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThanOrEqual(2));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(failed).toBeEmptyDOMElement();
  });

  it("shows the server's words when the inspection is on maps of two Telecom projects (409)", async () => {
    const conflict = { status: 409, body: { detail: 'this inspection is on maps of 2 projects; remove it from the maps of the others' } };
    routes[`GET ${CARDS}?audience=owner`] = () => conflict;
    routes[`GET ${PHOTOS}`] = () => conflict;
    const host = mount(panel(layers));
    await vi.waitFor(() => expect(host.textContent).toContain('remove it from the maps of the others'));
  });

  it('asks nothing for layers that are not photo inspections', async () => {
    const host = mount(panel([{ id: 'Lsites', name: 'Sites', type: 'vector', metadata: { original_format: 'geojson' } }]));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(calls).toEqual([]);
    expect(host).toBeEmptyDOMElement();
  });

  it('lists the cards for the chosen reader, opens an answer, and opens a listed photo on the marking screen', async () => {
    const noGps: FakePhoto = { ...second, lat: null, lon: null };
    const server = serve([PHOTO, noGps]);
    routes[`GET ${CARDS}?audience=owner`] = () => ({
      status: 200,
      body: {
        cards: [{ id: 'equipment', title: 'What equipment is on this tower?', status: 'cant_tell', preview: 'Nothing counted yet.' }],
      },
    });
    routes[`GET ${CARDS}?audience=technician`] = () => ({
      status: 200,
      body: {
        cards: [{ id: 'photos_to_check', title: 'Which photos still need checking?', status: 'ready', preview: '2 photos to check.' }],
      },
    });
    const map = { flyTo: vi.fn() };
    mount(panel(layers, map as unknown as MLMap));

    await findText('What equipment is on this tower?');
    expect(byText('2 photos')).not.toBeNull();
    click(await findButton('Technician'));
    const check = await findButton(/^Which photos still need checking/);
    check.focus();
    click(check);
    // whoever works with keys is taken to the answer, and back to its check
    await vi.waitFor(() => expect(document.activeElement?.textContent).toBe('Which photos still need checking?'));
    const back = await findButton('Checks');
    back.focus();
    click(back);
    await vi.waitFor(() => expect(document.activeElement).toBe(document.querySelector('[data-answer=photos_to_check]')));
    click(document.activeElement as HTMLElement);
    // the answer's first sentence is said large, the rest under it
    const { what } = server.photosToCheck();
    const first = what.slice(0, what.indexOf('. ') + 1);
    await findText(first);
    expect(byText(what.slice(first.length + 1))).not.toBeNull();
    // The second photo has no GPS position: tapping it opens the photo, never the map at 0, 0.
    click(await findButton(/^DJI_0002\.JPG/));
    await findText(/^Photo 2 of 2/);
    expect(map.flyTo).not.toHaveBeenCalled();
  });

  it('open with the questions of the role saved on the account, and save another when it is picked', async () => {
    serve([PHOTO]);
    routes['GET /api/user/report-audience'] = () => ({ status: 200, body: { audience: 'technician', source: 'user' } });
    routes['PUT /api/user/report-audience'] = (body) => ({ status: 200, body: { ...(body as object), source: 'user' } });
    for (const role of ['technician', 'manager'])
      routes[`GET ${CARDS}?audience=${role}`] = () => ({
        status: 200,
        body: { cards: [{ id: 'equipment', title: `What does the ${role} ask?`, status: 'ready', preview: '' }] },
      });
    mount(panel(layers));
    await findText('What does the technician ask?');
    click(await findButton('Manager'));
    await findText('What does the manager ask?');
    expect(calls.filter(({ method }) => method === 'PUT')).toEqual([
      { method: 'PUT', url: '/api/user/report-audience', body: { audience: 'manager' } },
    ]);
  });

  it('"Check photos" opens the first photo the server lists', async () => {
    // Both photos have counted dishes; the second also has antennas marked and never found. The old client rule
    // (nothing waits and something is counted) said every photo was checked; the server lists the second one.
    const server = serve([PHOTO, second]);
    for (const p of [PHOTO, second]) {
      found(server, p.sha256, []);
      server.setReview(p.sha256, { part: 'tower_dish', kept: [], rejected: [], fixed: [], added: [] });
    }
    server.setMarks(second.sha256, { part: 'tower_antenna', marks: [ANTENNA], lookalike_marks: [] });
    routes[`GET ${CARDS}?audience=owner`] = () => ({ status: 200, body: { cards: [] } });
    mount(panel(layers));
    click(await findButton(/Check photos/));
    await findText(/^Photo 2 of 2/);
    expect(byText(/Every photo/)).toBeNull();
  });

  it('another inspection on the map has its own checks; one that fails says why, and a place flies there', async () => {
    serve([PHOTO]);
    const other = 'LtowerCD34';
    const title = 'Is anything loose?';
    for (const [id, preview] of [
      [LAYER, 'The first mast.'],
      [other, 'The second mast.'],
    ])
      routes[`GET /api/towers/layer/${id}/cards?audience=owner`] = () => ({
        status: 200,
        body: { cards: [{ id: 'defects', title, status: 'ready', preview }] },
      });
    routes[`GET /api/towers/layer/${other}/photos`] = () => ({ status: 200, body: { photos: [PHOTO] } });
    routes[`GET /api/towers/layer/${other}/cards/defects?audience=owner`] = () => ({ status: 422, body: { detail: 'No close-up yet.' } });
    const answer = {
      id: 'defects',
      title,
      status: 'ready',
      preview: '',
      what: 'One bolt.',
      why: 'Why',
      todo: 'Todo',
      how_sure: { level: 'high', label: 'High', bars: 3, because: [], surer: null },
      facts: [],
      items: [{ id: 'leg', title: 'North leg', detail: 'a loose bolt', lon: 30.06, lat: -1.94 }],
      progress: null,
    };
    routes[`GET ${CARDS}/defects?audience=owner`] = () => ({ status: 200, body: answer });
    const map = { flyTo: vi.fn() };
    mount(panel([...layers, { ...layers[0], id: other, name: 'Mast 34' }], map as unknown as MLMap));

    await findText('The first mast.');
    const pick = await findBy(() => document.querySelector<HTMLSelectElement>('select[aria-label="Photo inspection"]'), 'the inspections');
    expect([...pick.options].map((o) => o.text)).toEqual(['Mast 12', 'Mast 34']);
    Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')?.set?.call(pick, other);
    pick.dispatchEvent(new Event('change', { bubbles: true }));
    await findText('The second mast.');
    click(await findButton(/^Is anything loose/));
    await findText('No close-up yet.');
    click(await findButton(/Back to the checks/));
    await findText('The second mast.');

    const again = await findBy(() => document.querySelector<HTMLSelectElement>('select[aria-label="Photo inspection"]'), 'the inspections');
    Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')?.set?.call(again, LAYER);
    again.dispatchEvent(new Event('change', { bubbles: true }));
    await findText('The first mast.');
    click(await findButton(/^Is anything loose/));
    click(await findButton(/^North leg/));
    expect(map.flyTo).toHaveBeenCalledWith(expect.objectContaining({ center: [30.06, -1.94] }));
  });

  it('"Check photos" says the server\'s words when every photo is checked', async () => {
    const server = serve([PHOTO]);
    found(server, SHA, []);
    server.setReview(SHA, { part: 'tower_dish', kept: [], rejected: [], fixed: [], added: [] });
    routes[`GET ${CARDS}?audience=owner`] = () => ({ status: 200, body: { cards: [] } });
    mount(panel(layers));
    click(await findButton(/Check photos/));
    await findText('Every photo is checked: each photo with marks has its count.');
    expect(byText(/^Photo 1 of 1/)).not.toBeNull();
    click(await findButton('Close the photo screen')); // and back to the checks on the map
    await vi.waitFor(() => expect(byText(/^Photo 1 of 1/)).toBeNull());
    expect(byButton(/Check photos/)).not.toBeNull();
  });
});

describe('answer places', () => {
  const answer = (items: CardAnswerCore['items']): CardAnswerCore => ({
    what: 'What',
    why: 'Why',
    todo: 'Todo',
    how_sure: { level: 'high', label: 'High', bars: 3, because: [], surer: null },
    facts: [],
    items,
    progress: null,
  });

  it('flies to a place with a position and lists one without a position with no action', async () => {
    const onGoTo = vi.fn();
    mount(
      <AnswerBody
        answer={answer([
          { id: 'a', title: 'Placed', detail: 'here', lon: 30.06, lat: -1.94 },
          { id: 'b', title: 'Unplaced', detail: 'no GPS position', lon: null, lat: null },
        ])}
        onGoTo={onGoTo}
      />,
    );
    click(await findButton(/^Placed/));
    expect(onGoTo).toHaveBeenCalledWith(30.06, -1.94);
    expect(byButton(/^Unplaced/)).toBeNull();
    expect(byText('Unplaced')).not.toBeNull();
  });
});

describe('photo screen: asking Sage', () => {
  // A stand-in for the map's chat: the test plays Sage's reply by changing what the chat shows.
  let setSage: (change: Partial<SageLink>) => void = () => undefined;
  const send = vi.fn(async (_text: string) => undefined);
  function Screen() {
    const [sage, set] = useState<SageLink>({
      mapId: 'Mmap1',
      reply: 'An earlier answer.',
      replyMessageId: 4,
      waiting: false,
      actions: [],
      errors: [],
      send,
    });
    setSage = (change) => set((now) => ({ ...now, ...change }));
    return <PhotoMarking layerId={LAYER} layerName="Mast 12" photos={[PHOTO]} startIndex={0} onClose={vi.fn()} sage={sage} />;
  }
  function typeInto(input: HTMLInputElement, text: string) {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(input, text);
    input.dispatchEvent(new Event('input', { bubbles: true }));
  }

  it('sends the question about this photo to Sage, keeps it to learn from, and shows the answer here', async () => {
    serve();
    routes[`GET ${photoUrl(SHA)}/questions?audience=owner`] = () => ({
      status: 200,
      body: { summary: 'Nothing on this photo is ready to check yet.', questions: [] },
    });
    routes[`GET /api/towers/layer/${LAYER}/asked`] = () => ({ status: 200, body: { questions: ['Which antennas need fixing?'] } });
    routes[`POST /api/towers/layer/${LAYER}/asked`] = () => ({ status: 202, body: { kept: true } });
    mount(<Screen />);

    await findText('Others asked');
    expect(byButton('Which antennas need fixing?')).not.toBeNull();
    const input = await findBy(() => document.querySelector<HTMLInputElement>('input[aria-label="Ask Sage your own question"]'), 'the box');
    typeInto(input, 'Is the tower leaning?');
    click(await findButton('Ask Sage'));

    await vi.waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    const sent = send.mock.calls[0][0];
    expect(sent.startsWith('About photo 1 of 1 (taken ')).toBe(true);
    expect(sent.endsWith(' in the "Mast 12" inspection: Is the tower leaning?')).toBe(true);
    await vi.waitFor(() => expect(called('POST', `/api/towers/layer/${LAYER}/asked`)?.body).toEqual({ question: 'Is the tower leaning?' }));
    // The earlier answer is not this question's answer: Sage is still thinking.
    await findText('Sage is working…');
    expect(byText('An earlier answer.')).toBeNull();

    setSage({ waiting: false, reply: '**No lean seen.** The mast looks straight on this photo.', replyMessageId: 5 });
    await findText('No lean seen.');
    expect(byText('Sage is working…')).toBeNull();
  });
});
