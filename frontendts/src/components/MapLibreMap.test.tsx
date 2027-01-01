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
vi.mock('maplibre-gl', () => {
  class MadeUpMap {
    style: { sources: object; layers: object[] };
    constructor(options: { style: { sources: object; layers: object[] }; container: HTMLElement }) {
      this.style = options.style;
      const heard: Record<string, ((e: object) => void)[]> = {};
      const own: Record<string, unknown> = {
        on: (kind: string, heardBy: (e: object) => void) => (heard[kind] ??= []).push(heardBy),
        getStyle: () => structuredClone(this.style),
        getCanvas: () => document.createElement('canvas'),
        getContainer: () => options.container,
        getCanvasContainer: () => options.container,
        getProjection: () => ({ type: 'mercator' }),
        getCenter: () => ({ lng: 30, lat: -2 }),
        getBounds: () => ({ getWest: () => 29, getSouth: () => -3, getEast: () => 31, getNorth: () => -1 }),
        getZoom: () => 12,
        isStyleLoaded: () => true,
        getSource: () => ({ setData: () => undefined }),
        style: {},
      };
      setTimeout(() => {
        for (const heardBy of heard.load ?? []) heardBy({ type: 'load', target: map });
      });
      const map = new Proxy(own, { get: (_, name) => (name in own ? own[name as string] : name === 'then' ? undefined : () => undefined) });
      return map as unknown as MadeUpMap;
    }
  }
  class Control {}
  const maplibre = { Map: MadeUpMap, NavigationControl: Control, ScaleControl: Control, AJAXError: class extends Error {} };
  return { ...maplibre, default: maplibre };
});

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
function Screen({ working = false }: { working?: boolean }) {
  const mapRef = useRef(null);
  const [activeActions, setActiveActions] = useState<Props['activeActions']>(
    working
      ? [
          {
            map_id: 'M1',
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
    setActiveActions,
    addError,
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
