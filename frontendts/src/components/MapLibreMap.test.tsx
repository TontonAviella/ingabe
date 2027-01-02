import { apiFetch } from '@mundi/ee';
import { type ComponentProps, useRef, useState } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { toast } from 'sonner';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import MapLibreMap from '@/components/MapLibreMap';
import { MayEdit } from '@/lib/mayEdit';
import { allByText, click, findButton, mount, unmountAll } from '@/test/dom';

// The map with its chat, when the server refuses or is not reached: nothing a person wrote is lost, and each refusal is
// said. The map itself is made up: it holds a style and answers nothing else.
vi.hoisted(() => localStorage.setItem('ingabe.oneDrawer', '1'));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }));
vi.mock('@mundi/ee', () => {
  const fetch = vi.fn();
  return { apiFetch: fetch, fetchMaybeAuth: fetch, useIsReady: () => true, useIsSignedOut: () => false, useNoAnswer: () => false };
});
vi.mock('maplibre-gl', async () => (await import('@/test/outside')).madeUpMapLibre());

const answers: Record<string, () => Response> = {};
beforeEach(() => {
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {
        return undefined;
      }
      disconnect() {
        return undefined;
      }
    },
  );
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: () => undefined, removeEventListener: () => undefined }));
  const style = { version: 8, sources: {}, layers: [], metadata: { current_basemap: 'satellite' } };
  Object.assign(answers, {
    '/style.json': () => Response.json(style),
    '/basemaps/available': () =>
      Response.json({ styles: ['satellite', 'street'], display_names: { satellite: 'Satellite', street: 'Streets' } }),
  });
  vi.mocked(apiFetch).mockImplementation(async (url) => {
    const key = Object.keys(answers)
      .reverse()
      .find((part) => String(url).includes(part)); // what a test says itself comes first
    return key ? answers[key]() : Response.json({}, { status: 404 });
  });
});
afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
  for (const key of Object.keys(answers)) delete answers[key];
});

type Props = ComponentProps<typeof MapLibreMap>;
const addError = vi.fn();
function Screen({ working = false, ...given }: { working?: boolean } & Partial<Pick<Props, 'mapTree' | 'streamingText'>>) {
  const mapRef = useRef(null);
  const [activeActions] = useState<Props['activeActions']>(
    working
      ? [
          {
            map_id: 'M1',
            conversation_id: 5,
            ephemeral: true,
            action_id: 'a1',
            action: 'Looking',
            timestamp: '',
            completed_at: null,
            layer_id: null,
            status: 'active',
            updates: {},
          } as Props['activeActions'][number],
        ]
      : [],
  );
  const props = {
    mapId: 'M1',
    project: { id: 'P1', title: 'Made-up farm', industry: 'agriculture', maps: ['M1'] },
    mapData: { map_id: 'M1', project_id: 'P1', layers: [], changelog: [] },
    mapTree: { tree: [] },
    conversationId: 5,
    conversations: [],
    conversationsEnabled: true,
    readyState: 1,
    uploadingFiles: [],
    hiddenLayerIDs: [],
    layersSwitchedOff: [],
    land: { shown: () => null, show: vi.fn(), day: () => null, choose: vi.fn(), drawn: () => null, drew: vi.fn() },
    cardAsked: null,
    streamingText: '',
    errors: [],
  };
  const does = [
    'setConversationId',
    'openDropzone',
    'addTakenPhotos',
    'toggleLayerVisibility',
    'askCard',
    'dismissError',
    'invalidateProjectData',
    'invalidateMapData',
  ];
  const all = {
    ...props,
    ...Object.fromEntries(does.map((name) => [name, () => undefined])),
    mapRef,
    activeActions,
    addError,
    ...given,
  };
  return (
    <MemoryRouter>
      <MayEdit.Provider value>
        <MapLibreMap {...(all as unknown as Props)} />
      </MayEdit.Provider>
    </MemoryRouter>
  );
}

it('a question that could not be sent is back in the box', async () => {
  answers['/send'] = () => Response.json({ detail: 'The server is starting again. Try again in a minute.' }, { status: 503 });
  mount(<Screen />);
  click(await findButton(/Ask Sage/));
  await findButton('Send to Sage');
  const box = document.querySelector<HTMLInputElement>('input[aria-label="Ask Sage"]') as HTMLInputElement;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(box, 'How many trees stand here?');
  box.dispatchEvent(new Event('input', { bubbles: true }));
  click(await findButton('Send to Sage'));
  await vi.waitFor(() => expect(addError).toHaveBeenCalledWith('The server is starting again. Try again in a minute.', true));
  await vi.waitFor(() => expect(box.value).toBe('How many trees stand here?'));
});

it('a stop that was refused or never arrived is not said to have worked', async () => {
  mount(<Screen working />);
  click(await findButton(/Ask Sage/));
  answers['/cancel'] = () => Response.json({}, { status: 500 });
  click(await findButton('Stop Sage'));
  await vi.waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
  answers['/cancel'] = () => {
    throw new Error('No connection. Try again when it returns.');
  };
  click(await findButton('Stop Sage'));
  await vi.waitFor(() => expect(toast.error).toHaveBeenCalledTimes(2));
  expect(vi.mocked(toast.error).mock.calls).toEqual([['Could not stop Sage. Try again.'], ['Could not stop Sage. Try again.']]);
  expect(toast.success).not.toHaveBeenCalled();
});

it('a background the server refuses is said', async () => {
  answers['/basemaps/street'] = () => Response.json({ detail: 'x' }, { status: 500 });
  mount(<Screen />);
  await vi.waitFor(() => expect(allByText('Streets').length).toBeGreaterThan(0));
  const streets = allByText('Streets')[0];
  click((streets.closest('button,[role=radio]') ?? streets) as HTMLElement);
  await vi.waitFor(() => expect(toast.error).toHaveBeenCalledWith("Couldn't change the background. Try again."));
});

it('the answer being written is shown until the conversation holds it, and then once', async () => {
  const said = (id: number, role: string, content: string) => ({
    id,
    role,
    content,
    has_tool_calls: false,
    map_id: 'M1',
    created_at: `2027-01-02T08:00:0${id}Z`,
  });
  const chat = (...messages: ReturnType<typeof said>[]) => ({
    project_id: 'P1',
    tree: [{ map_id: 'M1', messages, fork_reason: null, created_on: '2027-01-02T08:00:00Z', diff_from_previous: null }],
  });
  const text = 'The plants are green.';
  mount(<Screen mapTree={chat(said(1, 'user', 'How green is it?'))} streamingText={text} />);
  click(await findButton(/Ask Sage/));
  await vi.waitFor(() => expect(allByText(text)).toHaveLength(1));
  await findButton('Stop Sage');
  unmountAll();
  // it came with the conversation before the line said that it is saved
  mount(<Screen mapTree={chat(said(1, 'user', 'How green is it?'), said(2, 'assistant', text))} streamingText={text} />);
  click(await findButton(/Ask Sage/));
  await findButton('Send to Sage');
  await vi.waitFor(() => expect(allByText(text)).toHaveLength(1));
});
