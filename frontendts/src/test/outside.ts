// What the page of a project has from outside, made up: the map program, which draws nothing but keeps its style and tells of its changes
// as MapLibre does, and the chat's line. They stand in while the app is loaded (vi.mock), so nothing of the app is imported here.

type Hears = (e: object) => void;
interface Drawn {
  id: string;
  source?: string;
  layout?: Record<string, unknown>;
}
interface Style {
  layers: Drawn[];
  sources: Record<string, unknown>;
}

/** The map that is on the screen. */
export const onScreen = {
  style: { layers: [], sources: {} } as Style,
  /** Says to the app that something happened on it. */
  tell: (_kind: string, _e?: object): void => undefined,
  /** What lies under a finger, by the layer that draws it. */
  under: {} as Record<string, object>,
  /** How often something changed on it. */
  changes: 0,
  /** Where it was sent to look, one after the other. */
  looked: [] as unknown[],
};

/** For `vi.mock('maplibre-gl', async () => (await import('@/test/outside')).madeUpMapLibre())`. */
export function madeUpMapLibre() {
  class MadeUpMap {
    constructor({ style: first, container }: { style: Style; container: HTMLElement }) {
      const heard = new Map<string, Hears[]>();
      const own = onScreen; // of two maps one after the other, the one on the screen
      own.style = structuredClone(first);
      const tell = (kind: string, e: object = {}) => {
        for (const hears of [...(heard.get(kind) ?? [])]) hears({ type: kind, target: map, ...e });
      };
      own.tell = tell;
      const layer = (id: string) => own.style.layers.find((one) => one.id === id);
      let soon: ReturnType<typeof setTimeout> | null = null;
      const changed = (kinds = ['styledata', 'idle']) => {
        own.changes += 1;
        if (kinds.length < 3 && soon) return;
        soon = setTimeout(() => {
          soon = null;
          for (const kind of kinds) tell(kind);
        });
      };
      // some are heard for one layer alone: nothing here happens to one layer
      const on = (kind: string, hears: Hears | string) => {
        if (typeof hears !== 'string') heard.set(kind, [...(heard.get(kind) ?? []), hears]);
        return map;
      };
      const off = (kind: string, hears: Hears | string) => {
        heard.set(
          kind,
          (heard.get(kind) ?? []).filter((one) => one !== hears),
        );
        return map;
      };
      const does: Record<string, unknown> = {
        on,
        off,
        once: (kind: string, hears: Hears) => {
          const once = (e: object) => {
            off(kind, once);
            hears(e);
          };
          if (kind === 'idle') changed();
          return on(kind, once);
        },
        getStyle: () => structuredClone(own.style),
        setStyle: (next: Style) => {
          own.style = structuredClone(next);
          changed(['styledata', 'style.load', 'idle']);
        },
        getLayer: layer,
        addLayer: (one: Drawn) => {
          own.style.layers.push(one);
          changed();
        },
        removeLayer: (id: string) => {
          own.style.layers = own.style.layers.filter((one) => one.id !== id);
          changed();
        },
        getSource: (id: string) => (id in own.style.sources ? { setData: () => undefined } : undefined),
        addSource: (id: string, source: object) => {
          own.style.sources[id] = source;
          changed();
        },
        removeSource: (id: string) => {
          delete own.style.sources[id];
        },
        getLayoutProperty: (id: string, name: string) => layer(id)?.layout?.[name],
        setLayoutProperty: (id: string, name: string, value: unknown) => {
          const one = layer(id);
          if (!one || one.layout?.[name] === value) return; // as MapLibre does
          one.layout = { ...one.layout, [name]: value };
          changed();
        },
        // the app's own round buttons ("Whole farm") are made this way too
        addControl: (control: { onAdd?: (map: unknown) => HTMLElement }) => {
          const element = 'setProps' in control ? null : control.onAdd?.(map); // (deck.gl's wants to draw)
          if (element) container.append(element);
        },
        removeControl: (control: { onRemove?: (map: unknown) => void }) => control.onRemove?.(map),
        queryRenderedFeatures: (_: unknown, { layers = [] }: { layers?: string[] } = {}) =>
          layers.flatMap((id) => (id in own.under ? [{ properties: own.under[id], layer: { id }, source: id }] : [])),
        getCanvas: () => document.createElement('canvas'),
        getContainer: () => container,
        getCanvasContainer: () => container,
        getProjection: () => ({ type: 'mercator' }),
        getCenter: () => ({ lng: 30.1, lat: -2.1 }),
        getBounds: () => ({ getWest: () => 30.099, getSouth: () => -2.101, getEast: () => 30.101, getNorth: () => -2.099 }),
        getZoom: () => 18,
        getBearing: () => 0,
        getPitch: () => 0,
        isStyleLoaded: () => true,
        isMoving: () => false,
        loaded: () => true,
        project: () => ({ x: 400, y: 300 }),
        unproject: () => ({ lng: 30.1, lat: -2.1 }),
        cameraForBounds: () => ({ center: [30.1, -2.1], zoom: 18 }),
        fitBounds: (to: unknown) => own.looked.push(to),
        style: {},
      };
      const map = new Proxy(does, {
        get: (_, name) => (name in does ? does[name as string] : name === 'then' ? undefined : () => undefined),
      });
      setTimeout(() => tell('load'));
      // whatever else the app asks of its map is answered with nothing
      return map as unknown as MadeUpMap;
    }
  }
  class Control {}
  class Marker {
    private element: HTMLElement;
    constructor({ element = document.createElement('div') }: { element?: HTMLElement } = {}) {
      this.element = element;
    }
    setLngLat = () => this;
    addTo = () => this;
    remove = () => this.element.remove();
  }
  const all = { Map: MadeUpMap, NavigationControl: Control, ScaleControl: Control, Marker, AJAXError: class extends Error {} };
  return { ...all, default: all };
}

/** The chat's line: it opens, and it brings what the server says. */
export const line = { opens: (): void => undefined, brings: (_said: object): void => undefined };

/** For `vi.mock('react-use-websocket', async () => (await import('@/test/outside')).madeUpLine())`. */
export async function madeUpLine() {
  const [{ useState }, { flushSync }] = await Promise.all([import('react'), import('react-dom')]);
  return {
    default: (_url: string, does: { onOpen: () => void }) => {
      const [lastMessage, hear] = useState<MessageEvent | null>(null);
      line.opens = () => flushSync(does.onOpen);
      line.brings = (said) => flushSync(() => hear(new MessageEvent('message', { data: JSON.stringify(said) })));
      return { lastMessage, readyState: 1 };
    },
  };
}
