import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';
import Sharing from '@/pages/Sharing';
import { byText, findText, mount, unmountAll } from '@/test/dom';

// The owner of Ingabe sees who shared which map with whom, when, where and what came of it; nobody else does.
const session = vi.hoisted(() => ({ me: { is_staff: true, is_owner: true, user: { email: 'owner@example.rw' } } }));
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

function answer(shared: unknown[]) {
  const asked = vi.fn(async () => new Response(JSON.stringify({ shared }), { status: 200 }));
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
    const facts = document.querySelector('p.flex')?.textContent;
    expect(facts).toContain('3 shared');
    expect(facts).toContain('1 new to Ingabe');
  });

  it('shows and asks nothing for anybody but the owner', async () => {
    session.me.is_owner = false;
    const asked = answer([ROW]);
    open();
    await findText('Only the owner of Ingabe can see this.');
    expect(asked).not.toHaveBeenCalled();
  });
});
