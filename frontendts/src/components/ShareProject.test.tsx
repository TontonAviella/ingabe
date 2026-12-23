import { apiFetch } from '@mundi/ee';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { toast } from 'sonner';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { type ProjectPeople, ShareProject } from '@/components/ShareProject';
import { byButton, byText, click, findButton, findText, mount, unmountAll } from '@/test/dom';

// Sharing gives each person a map of their own (Roger, 2026-12-23): what one changes or deletes never touches the other's.
vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));
vi.mock('sonner', () => ({ toast: Object.assign(vi.fn(), { error: vi.fn() }) }));
const fetchMock = vi.mocked(apiFetch);

const OWNER = { user_id: 'u-owner', email: 'owner@example.rw', role: null };
const COLLEAGUE = { user_id: 'u-colleague', email: 'colleague@example.rw', role: null };

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

function type(email: string) {
  const input = document.querySelector('input[aria-label="Email of the person"]') as HTMLInputElement | null;
  if (!input) throw new Error('no email box');
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(input, email);
  input.dispatchEvent(new Event('input', { bubbles: true }));
}

/** A server that answers with `people`, changed by what is sent to it. */
function serve(
  people: ProjectPeople,
  on: (method: string, url: string, body: { email: string; again: boolean }) => Partial<ProjectPeople>,
) {
  const sent: { method: string; url: string; body: unknown }[] = [];
  let now = people;
  fetchMock.mockImplementation(async (url, init) => {
    const method = init?.method ?? 'GET';
    if (method !== 'GET') {
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      sent.push({ method, url: String(url), body });
      now = { ...now, ...on(method, String(url), body) };
    }
    return json(now);
  });
  return sent;
}

const GIVEN = [{ email: 'colleague@example.rw', since: '2026-12-23T08:00:00Z' }];
const MINE: ProjectPeople = { owner: OWNER, people: [], is_owner: true, can_share: true, colleagues: [COLLEAGUE] };

/** The dialog's own Share button (the one that opened it is also labelled Share). */
function submit(): Element {
  const button = document.querySelector('form button[type="submit"]');
  if (!button) throw new Error('no submit button');
  return button;
}

async function openShare({ focused = false } = {}) {
  mount(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ShareProject projectId="P1" />
    </QueryClientProvider>,
  );
  const share = await findButton(/^Share$/);
  if (focused) share.focus();
  click(share);
}

afterEach(() => {
  unmountAll();
  fetchMock.mockReset();
  vi.mocked(toast).mockReset();
});

describe('sharing a map', () => {
  it('gives a colleague their own map at once, and one more only when that is asked', async () => {
    const sent = serve(MINE, () => ({ given: GIVEN }));
    await openShare();
    await findText('owner@example.rw');
    expect(byText(/nothing they do changes this one/)).not.toBeNull();
    expect(byText(/None of your other maps are shared/)).not.toBeNull();
    expect(document.querySelector('datalist option')?.getAttribute('value')).toBe('colleague@example.rw');
    type('Colleague@example.rw');
    click(submit());
    await findText('Has their own map since 23 Dec');
    type('Colleague@example.rw');
    click(submit());
    await vi.waitFor(() => expect(toast).toHaveBeenCalledTimes(2));
    click(await findButton('Give colleague@example.rw one more, as this map is now'));
    await vi.waitFor(() => expect(toast).toHaveBeenCalledTimes(3));
    expect(vi.mocked(toast).mock.calls.map(([words]) => words)).toEqual([
      'Colleague@example.rw has their own map now.',
      'Colleague@example.rw has their own map already. “Give again” makes them one more.',
      'colleague@example.rw has one more map, as this one is now.',
    ]);
    expect(sent.map((s) => s.body)).toEqual([
      { email: 'Colleague@example.rw', again: false },
      { email: 'Colleague@example.rw', again: false },
      { email: 'colleague@example.rw', again: true },
    ]);
  });

  it('invites anybody else, and the invitation can be withdrawn until they open Ingabe', async () => {
    const sent = serve(MINE, (method) => ({
      invited: method === 'PUT' ? [{ id: 9, email: 'client@example.com', until: '2027-01-22T08:00:00Z', can_withdraw: true }] : [],
    }));
    await openShare();
    await findText('owner@example.rw');
    type('client@example.com');
    click(submit());
    await findText(/Invited, not opened yet · waits until 22 Jan/);
    expect(vi.mocked(toast).mock.calls[0][0]).toBe('client@example.com is invited, and gets their own map when they open Ingabe.');
    click(await findButton('Withdraw the invitation of client@example.com'));
    await vi.waitFor(() => expect(byText(/Invited, not opened yet/)).toBeNull());
    expect(sent.map((s) => `${s.method} ${s.url}`)).toEqual(['PUT /api/projects/P1/people', 'DELETE /api/projects/P1/invitations/9']);
  });

  it('is there for who works on the map of another too, who does not change who works on it', async () => {
    const me = { user_id: 'u-me', email: 'me@example.rw', role: 'editor' as const };
    serve({ ...MINE, people: [me], is_owner: false }, () => ({ given: GIVEN }));
    await openShare();
    await findText('Works on this same map');
    expect(byButton(/Stop sharing/)).toBeNull();
    type('colleague@example.rw');
    click(submit());
    await findText('Has their own map since 23 Dec');
  });

  it('lets the owner stop sharing the very map with somebody', async () => {
    const sent = serve({ ...MINE, people: [{ ...COLLEAGUE, role: 'editor' }] }, () => ({ people: [] }));
    await openShare();
    click(await findButton('Stop sharing with colleague@example.rw'));
    await vi.waitFor(() => expect(byText('Works on this same map')).toBeNull());
    expect(sent[0]).toEqual({ method: 'DELETE', url: '/api/projects/P1/people/u-colleague', body: undefined });
  });

  it('is not there for who only looks at the map of another', async () => {
    fetchMock.mockResolvedValue(
      json({ ...MINE, people: [{ ...COLLEAGUE, role: 'viewer' }], is_owner: false, can_share: false, colleagues: [] }),
    );
    await openShare();
    await findText('Looks at this same map');
    expect(document.querySelector('form')).toBeNull();
  });

  it('shows why the server refused', async () => {
    fetchMock.mockImplementation(async (_url, init) =>
      init?.method === 'PUT' ? json({ detail: 'A drone map on it is still being prepared. Share it when it is ready.' }, 409) : json(MINE),
    );
    await openShare();
    await findText('owner@example.rw');
    type('colleague@example.rw');
    click(submit());
    await vi.waitFor(() => expect(vi.mocked(toast.error)).toHaveBeenCalled());
    expect(vi.mocked(toast.error).mock.calls[0][0]).toContain('still being prepared');
  });

  it('gives the focus back to the button that opened it', async () => {
    fetchMock.mockImplementation(async () => json(MINE));
    await openShare({ focused: true });
    const share = byButton(/^Share$/);
    await findText('Share this map');
    expect(document.activeElement).not.toBe(share);
    click(await findButton('Close'));
    await vi.waitFor(() => expect(byText('Share this map')).toBeNull());
    await vi.waitFor(() => expect(document.activeElement).toBe(share));
  });
});
