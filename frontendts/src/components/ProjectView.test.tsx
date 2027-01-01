import { webcrypto } from 'node:crypto';
import { fetchMaybeAuth } from '@mundi/ee';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { toast } from 'sonner';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import ProjectView from '@/components/ProjectView';
import { findText, mount, unmountAll } from '@/test/dom';

// A file goes to the server in pieces. What the page does when a piece, or an answer on the way, does not come.
const page = vi.hoisted(() => ({ map: null as null | { mapData: unknown; addTakenPhotos: (files: File[]) => void }, signedOut: false }));
vi.mock('sonner', () => ({
  toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn(), info: vi.fn(), loading: vi.fn(), dismiss: vi.fn() }),
}));
vi.mock('react-use-websocket', () => ({ default: () => ({ lastMessage: null, readyState: 1 }) }));
vi.mock('@/components/MapLibreMap', () => ({
  default: (props: NonNullable<typeof page.map>) => {
    page.map = props;
    return null;
  },
}));
vi.mock('@mundi/ee', () => {
  const ask = vi.fn();
  return { apiFetch: ask, fetchMaybeAuth: ask, useIsReady: () => true, useIsSignedOut: () => page.signedOut, useNoAnswer: () => false };
});

const PIECES = 20;
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const gateway = () => new Response('<html>Bad Gateway</html>', { status: 502, statusText: 'Bad Gateway' });
/** What the server answers, by the last word of the address; a test puts another answer in. */
let answers: Record<string, () => Response>;
/** The pieces that were sent, and the one the server refuses. */
let sent: number[];
let refused: number | null;

class Sending extends EventTarget {
  upload = new EventTarget();
  status = 0;
  responseText = '';
  private piece = 0;
  open(_method: string, url: string) {
    this.piece = Number(new URL(url, 'https://ingabe.example').searchParams.get('part_number'));
  }
  setRequestHeader() {
    // nothing to keep
  }
  send() {
    setTimeout(() => {
      sent.push(this.piece);
      this.status = this.piece === refused ? 413 : 200;
      this.responseText = JSON.stringify({ etag: `e${this.piece}` });
      this.dispatchEvent(new Event('load'));
    }, 5);
  }
}

/** The same photo each time it is chosen: one letter a piece. */
function photo(): File {
  const file = new File(['a'.repeat(PIECES)], 'photo.tif', { lastModified: 1 });
  file.slice = () => ({ arrayBuffer: async () => new ArrayBuffer(1) }) as unknown as Blob;
  return file;
}
const show = () =>
  mount(
    <MemoryRouter initialEntries={['/project/P1/M1']}>
      <Routes>
        <Route path="/project/:projectId/:versionIdParam" element={<ProjectView />} />
      </Routes>
    </MemoryRouter>,
  );
async function add() {
  await vi.waitFor(() => expect(page.map?.mapData).toBeTruthy());
  page.map?.addTakenPhotos([photo()]);
}
const told = (times: number) =>
  vi.waitFor(() => {
    expect(toast.error).toHaveBeenCalledTimes(times);
    return vi.mocked(toast.error).mock.lastCall?.[0];
  }, 3000);
const NOT_ANSWERED = "Couldn't upload photo.tif: The server is not answering right now (502). Try again in a moment.";
const rest = () => new Promise((r) => setTimeout(r, 100));

beforeEach(() => {
  page.map = null;
  page.signedOut = false;
  sent = [];
  refused = null;
  answers = {
    P1: () => json({ id: 'P1', title: 'Hill map', maps: ['M1'], can_edit: true, industry: 'agriculture' }),
    M1: () => json({ map_id: 'M1', project_id: 'P1', layers: [], changelog: [], display_as_diff: false, diff: null }),
    conversations: () => json([]),
    tree: () => json({ tree: [] }),
    'upload-multipart-init': () =>
      json({
        upload_id: 'U',
        s3_key: 'K',
        layer_id: 'L9',
        part_size: 1,
        total_parts: PIECES,
        dag_child_map_id: 'M2',
        dag_parent_map_id: 'M1',
      }),
    'upload-multipart-status': () => json({ exists: true, parts: sent.map((n) => ({ part_number: n, etag: `e${n}` })) }),
    'upload-multipart-complete': () => json({}),
    'upload-complete': () => json({ name: 'photo', id: 'L9', type: 'raster', dag_child_map_id: null }),
    'render-status': () => json({ ready: true, status: 'ready' }),
  };
  vi.mocked(fetchMaybeAuth).mockImplementation(async (url) => {
    const last = String(url).split('?')[0].split('/').filter(Boolean).at(-1) as string;
    return answers[last]?.() ?? json({}, 404);
  });
  vi.stubGlobal('crypto', webcrypto);
  vi.stubGlobal('XMLHttpRequest', Sending);
  vi.stubGlobal('confirm', vi.fn().mockReturnValue(true));
  localStorage.clear();
});
afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

it('one missed answer while an added photo is prepared is asked again, and the photo is not called failed', async () => {
  let asked = 0;
  answers['render-status'] = () => {
    asked += 1;
    if (asked === 1) throw new TypeError('Failed to fetch');
    return json({ ready: true, status: 'ready' });
  };
  show();
  await add();
  await vi.waitFor(() => expect(toast.success).toHaveBeenCalledWith('photo added'), 4000);
  expect(asked).toBe(2);
  expect(toast.error).not.toHaveBeenCalled();
});

it('a refused piece stops the file, and a server that is away does not lose what has arrived', async () => {
  refused = 1;
  show();
  await add();
  await told(1);
  await rest();
  expect(sent.length).toBeLessThan(PIECES); // those on their way still arrive, no new ones are sent

  // added again while the server restarts: nothing is sent, and what arrived is still known
  const arrived = sent.filter((n) => n !== 1);
  refused = null;
  sent = [];
  answers['upload-multipart-status'] = gateway;
  await add();
  expect(await told(2)).toBe(NOT_ANSWERED);
  expect(sent).toEqual([]);

  answers['upload-multipart-status'] = () => json({ exists: true, parts: arrived.map((n) => ({ part_number: n, etag: `e${n}` })) });
  await add();
  await vi.waitFor(() => expect(toast.success).toHaveBeenCalledWith('photo added'), 4000);
  const share = Math.round((arrived.length / PIECES) * 100);
  expect(window.confirm).toHaveBeenCalledWith(
    `${share}% of "photo.tif" has already arrived. Send only the rest? Cancel sends all of it again.`,
  );
  expect(sent).toHaveLength(PIECES - arrived.length);
});

it('a file the server cannot take in says so in plain words, whichever step it was', async () => {
  show();
  for (const [n, step] of ['upload-multipart-init', 'upload-multipart-complete'].entries()) {
    const usual = answers[step];
    answers[step] = gateway;
    await add();
    expect(await told(n + 1), step).toBe(NOT_ANSWERED);
    answers[step] = usual;
    await rest();
  }
});

it('someone signed out on a map is led to sign in and back to this map', async () => {
  page.signedOut = true;
  window.history.replaceState(null, '', '/project/P1/M1');
  show();
  await findText("You're signed out", 'h1');
  const link = [...document.querySelectorAll('a')].find((a) => a.textContent === 'Sign in');
  expect(link?.getAttribute('href')).toBe('/auth/login?return_to=%2Fproject%2FP1%2FM1');
  window.history.replaceState(null, '', '/');
});
