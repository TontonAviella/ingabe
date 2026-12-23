import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';
import Sharing from '@/pages/Sharing';
import { byText, findText, mount, unmountAll } from '@/test/dom';

// The owner of Ingabe sees who shared which map with whom, when, where and what came of it; nobody else does.
const session = vi.hoisted(() => ({ me: { is_staff: true, is_owner: true, user: { email: 'owner@example.rw' } } }));
vi.mock('sonner', () => ({ toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }) }));
vi.mock('@/components/auth/WorkOSSession', () => ({ useWorkOSSession: () => session }));

const ROW = {
  at: '2026-12-23T08:00:00+00:00',
  got_at: '2026-12-24T09:30:00+00:00',
  until: null,
  from: 'owner@example.rw',
  to: 'client@example.com',
  map: 'Hill farm',
  place: 'Kabarama cell, Ruhango sector, Ruhango district',
  gave: ['Drone map', '172 photos'],
  now: 'has',
  passed_on: true,
  new_person: true,
};

const PEOPLE = [
  { id: 'u-new', email: 'new@example.com', company: null, asked_today: 3, a_day: 30, owner: false },
  { id: 'u-owner', email: 'owner@example.rw', company: 'Ingabe', asked_today: 0, a_day: null, owner: true },
];

function answer(shared: unknown[]) {
  const people = structuredClone(PEOPLE);
  const asked = vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'PUT') people[0].a_day = JSON.parse(String(init.body)).a_day;
    return new Response(JSON.stringify(url.includes('/questions') ? { people, usual: 30 } : { shared }), { status: 200 });
  });
  vi.stubGlobal('fetch', asked);
  return asked;
}

function open() {
  mount(
    <QueryClientProvider client={new QueryClient()}>
      <Sharing />
    </QueryClientProvider>,
  );
}

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
  session.me.is_owner = true;
});

describe('Sharing: every map that was shared', () => {
  it('says who, to whom, when, which map, where, what went along and what came of it', async () => {
    answer([
      ROW,
      { ...ROW, to: 'late@example.com', got_at: null, until: '2027-01-22T08:00:00+00:00', now: 'waiting', gave: [], new_person: false },
      { ...ROW, at: null, got_at: null, to: 'colleague@example.rw', now: 'same_map', gave: [], place: null, new_person: false },
    ]);
    open();
    await findText(/client@example\.com/);
    for (const words of ['Has their own map', 'New to Ingabe', 'Kabarama cell, Ruhango sector, Ruhango district', 'Drone map, 172 photos'])
      expect(byText(words), words).not.toBeNull();
    expect(byText(/from a map they were given/)).not.toBeNull();
    expect(byText(/Invited, waits until 22 Jan/)).not.toBeNull();
    expect(byText('Works on the same map')).not.toBeNull();
    expect(byText('Before 23 Dec 2026, day not kept')).not.toBeNull();
    const facts = document.querySelector('p.flex-wrap')?.textContent;
    expect(facts).toContain('3 shared');
    expect(facts).toContain('1 new to Ingabe');
  });

  it('lets the owner decide how many questions a day each person may ask Sage', async () => {
    const asked = answer([]);
    open();
    const choice = () => document.querySelector<HTMLSelectElement>('select[aria-label="Questions to Sage for new@example.com"]');
    await findText('No company · 3 asked today');
    expect([...(choice()?.options ?? [])].map((o) => o.text)).toEqual(['No limit', '30 a day', 'No questions']);
    expect(choice()?.value).toBe('30');
    expect(document.querySelectorAll('select')).toHaveLength(1); // the owner's own questions have no limit to choose
    for (const [value, sent] of [
      ['no-limit', null],
      ['0', 0],
      ['30', 30],
    ] as const) {
      const select = choice();
      if (!select) throw new Error('no choice');
      Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')?.set?.call(select, value);
      select.dispatchEvent(new Event('change', { bubbles: true }));
      await vi.waitFor(() => {
        const put = asked.mock.calls.filter(([, init]) => init?.method === 'PUT').at(-1);
        expect(put?.[0]).toBe('/api/admin/companies/questions/u-new');
        expect(JSON.parse(String(put?.[1]?.body))).toEqual({ a_day: sent });
        expect(choice()?.disabled).toBe(false);
        expect(choice()?.value).toBe(value);
      });
    }
  });

  it('shows and asks nothing for anybody but the owner', async () => {
    session.me.is_owner = false;
    const asked = answer([ROW]);
    open();
    await findText('Only the owner of Ingabe can see this.');
    expect(asked).not.toHaveBeenCalled();
  });
});
