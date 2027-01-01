import { apiFetch } from '@mundi/ee';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { toast } from 'sonner';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  INDUSTRY_KEY,
  IndustryGate,
  type IndustryState,
  useFollowProjectIndustry,
  useIndustryKnown,
  YourIndustry,
} from '@/components/IndustryGate';
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { byRole, byText, click, findButton, findBy, findRole, findText, mount, unmountAll } from '@/test/dom';

// One industry at a time (Roger, 2026-10-13): opening a project of another industry switches the user into it, so the
// tabs, the lists, the cards and Sage never disagree about where they are.
vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));
vi.mock('sonner', () => ({ toast: Object.assign(vi.fn(), { error: vi.fn() }) }));
vi.mock('@/lib/miniworld', () => ({ buildScene: () => ({}), renderWorld: vi.fn() })); // drawing needs a real canvas
const fetchMock = vi.mocked(apiFetch);

const OPTIONS: IndustryState['options'] = [
  { key: 'agriculture', label: 'Agriculture', note: 'Farms, plots and crops' },
  { key: 'telecom', label: 'Telecom Towers', note: 'Masts, antennas and sites' },
];
const state = (industry: IndustryState['industry']): IndustryState => ({
  industry,
  source: 'you',
  company: null,
  can_choose: true,
  locked: false,
  options: OPTIONS,
});

function Project({ industry }: { industry?: 'agriculture' | 'telecom' }) {
  useFollowProjectIndustry(industry);
  return null;
}

function open(user: IndustryState, project?: 'agriculture' | 'telecom', copies = 1) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(INDUSTRY_KEY, user);
  mount(
    <QueryClientProvider client={client}>
      {Array.from({ length: copies }, (_, i) => (
        <Project key={i} industry={project} />
      ))}
    </QueryClientProvider>,
  );
  return client;
}

afterEach(() => {
  unmountAll();
  fetchMock.mockReset();
  vi.mocked(toast).mockReset();
  vi.mocked(toast.error).mockReset();
  vi.unstubAllGlobals();
});

describe('one industry at a time', () => {
  it('opening a Telecom project while in Agriculture switches the user into Telecom and says so', async () => {
    fetchMock.mockImplementation(async (_url, init) => {
      if (init?.method === 'PUT') return new Response(JSON.stringify(state('telecom')), { status: 200 });
      return new Response(JSON.stringify(state('agriculture')), { status: 200 });
    });
    const client = open(state('agriculture'), 'telecom');
    await findBy(() => (vi.mocked(toast).mock.calls.length ? true : null), 'the switch notice');
    const put = fetchMock.mock.calls.find(([, init]) => init?.method === 'PUT');
    expect(put?.[0]).toBe('/api/user/industry');
    expect(JSON.parse(String(put?.[1]?.body))).toEqual({ industry: 'telecom' });
    expect(client.getQueryData<IndustryState>(INDUSTRY_KEY)?.industry).toBe('telecom');
    expect(vi.mocked(toast).mock.calls[0][0]).toBe('This project is Telecom Towers: you are working in Telecom Towers now.');
  });

  it('a project without an industry is Agriculture, and nothing is switched when the user is already there', async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify(state('agriculture')), { status: 200 }));
    open(state('agriculture'));
    await new Promise((r) => setTimeout(r, 20));
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === 'PUT')).toBe(false);
    expect(toast).not.toHaveBeenCalled();
  });

  it('a map that mounts twice sends the switch once and says so once (2026-10-22: two PUTs within a second)', async () => {
    let release!: () => void;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    fetchMock.mockImplementation(async (_url, init) => {
      if (init?.method === 'PUT') {
        await held;
        return new Response(JSON.stringify(state('telecom')), { status: 200 });
      }
      return new Response(JSON.stringify(state('agriculture')), { status: 200 });
    });
    open(state('agriculture'), 'telecom', 2);
    await new Promise((r) => setTimeout(r, 20));
    release();
    await findBy(() => (vi.mocked(toast).mock.calls.length ? true : null), 'the switch notice');
    await new Promise((r) => setTimeout(r, 20));
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === 'PUT')).toHaveLength(1);
    expect(toast).toHaveBeenCalledTimes(1);
  });

  it('says when the industry could not be switched to the project, in its own words', async () => {
    fetchMock.mockImplementation(async (_url, init) =>
      init?.method === 'PUT' ? new Response('<html></html>', { status: 500 }) : new Response(JSON.stringify(state('agriculture'))),
    );
    const client = open(state('agriculture'), 'telecom');
    await vi.waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect(vi.mocked(toast.error).mock.calls[0][0]).toBe('This project is Telecom Towers, but your industry could not be switched to it.');
    expect(client.getQueryData<IndustryState>(INDUSTRY_KEY)?.industry).toBe('agriculture');
  });

  it('is asked for again when it did not load, and from the account it is kept as it is or changed', async () => {
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe = vi.fn();
        disconnect = vi.fn();
      },
    );
    let down = true;
    fetchMock.mockImplementation(async (_url, init) => {
      if (down) return new Response('{}', { status: 500 });
      return new Response(JSON.stringify(state(init?.method === 'PUT' ? 'telecom' : 'agriculture')));
    });
    const changes = () => fetchMock.mock.calls.filter(([, init]) => init?.method === 'PUT').map(([, init]) => init?.body);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const Known = () => <p>{useIndustryKnown() ? 'industry known' : 'industry not known'}</p>;
    mount(
      <QueryClientProvider client={client}>
        <IndustryGate />
        <Known />
        <DropdownMenu>
          <DropdownMenuTrigger>Account</DropdownMenuTrigger>
          <DropdownMenuContent>
            <YourIndustry />
          </DropdownMenuContent>
        </DropdownMenu>
      </QueryClientProvider>,
    );
    await findText('Ingabe could not load your industry.');
    expect(byText('industry not known')).not.toBeNull();
    down = false;
    click(await findButton('Try again'));
    await vi.waitFor(() => expect(byText('Ingabe could not load your industry.')).toBeNull());

    // Asked again later without an answer: what is known stays, and no screen covers the work.
    down = true;
    await client.invalidateQueries({ queryKey: INDUSTRY_KEY });
    expect(client.getQueryState(INDUSTRY_KEY)?.status).toBe('error');
    await new Promise((r) => setTimeout(r, 20));
    expect(byText('Ingabe could not load your industry.')).toBeNull();
    expect(byText('industry known')).not.toBeNull();
    down = false;
    await client.invalidateQueries({ queryKey: INDUSTRY_KEY });

    const openPicker = async () => {
      (await findButton('Account')).dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
      click(await findRole('menuitem', 'Your industry…'));
      await findText(/^Which world do you work in\?$/, 'h1');
    };
    await openPicker();
    click(await findButton('Keep Agriculture'));
    await vi.waitFor(() => expect(byRole('dialog')).toBeNull());
    expect(changes()).toEqual([]);

    await openPicker();
    (await findRole('radio', /Telecom Towers/)).dispatchEvent(new MouseEvent('dblclick', { bubbles: true }));
    await vi.waitFor(() => expect(byRole('dialog')).toBeNull());
    expect(changes()).toEqual(['{"industry":"telecom"}']);
  });
});
