import { ClipboardList, Layers3, MessageCircle, X } from 'lucide-react';
import type { CameraOptions, Map as MLMap } from 'maplibre-gl';
import {
  type ComponentType,
  createContext,
  type ReactNode,
  type RefObject,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { createPortal } from 'react-dom';
import { ErrorBoundary } from '@/components/ErrorBoundary';
import { HomeLink, RAIL, railItem, WIDE_PX } from '@/components/Rail';
import { useMayEdit } from '@/lib/mayEdit';
import type { Box } from '@/lib/openingView';

// One drawer for the map's tools, so nothing lies on the photo.
//
// Before: the layer list, the question cards, the field panel and Sage each placed themselves over the map by
// their own rule, and "Hide panels" put away only some of them. Here one column beside the map holds them all,
// one at a time; the map takes the room that is left and is never covered. Closing the drawer is "hide panels".
//
// On for everyone since 2026-11-19 (Roger: the many unordered panels made it hard to see the map and its
// analysis). The old placing is still one address away on a device, while the drawer proves itself: open any
// map with ?drawer=0 to turn the drawer off there and ?drawer=1 to turn it on again.
//
// Since 2026-12-21 this is the map's only rail (Roger: the icons and panels did not say what they were). Before, the
// app's own rail stood beside it with four icons that had no names, two of them for the same thing. In the order a
// person needs them: what the photo tells, the land plot by plot, a question of one's own, what the map shows.

export type Tool = 'layers' | 'questions' | 'fields' | 'sage';

const SWITCH_KEY = 'ingabe.oneDrawer';
const TOOL_KEY = 'ingabe.oneDrawer.tool';

/** Land seen from above, divided into plots. */
function Plots({ className }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      className={className}
      aria-hidden="true"
    >
      <path d="M4 5l16-1 1 15-18 1zM12 4.5l.5 15M3.5 13l8.7-.5M12.2 9.5l8.2-.5" />
    </svg>
  );
}

const TOOLS: { id: Tool; label: string; icon: ComponentType<{ className?: string }>; nothing: string }[] = [
  { id: 'questions', label: 'Answers', icon: ClipboardList, nothing: 'Answers show here for a drone photo or a tower inspection.' },
  { id: 'fields', label: 'Fields', icon: Plots, nothing: 'Outlining fields is not available for this photo.' },
  { id: 'sage', label: 'Ask Sage', icon: MessageCircle, nothing: '' },
  { id: 'layers', label: 'Layers', icon: Layers3, nothing: 'Nothing on this map yet.' },
];

/** Whether this device shows the one drawer: yes, unless it asked for the old placing. `?drawer=0` / `?drawer=1`
 * in the address sets and keeps the choice. */
export function oneDrawerWanted(): boolean {
  try {
    const asked = new URLSearchParams(window.location.search).get('drawer');
    if (asked === '1' || asked === '0') localStorage.setItem(SWITCH_KEY, asked);
    return localStorage.getItem(SWITCH_KEY) !== '0';
  } catch {
    // private window or blocked storage: the address alone decides, for this visit
    return new URLSearchParams(window.location.search).get('drawer') !== '0';
  }
}

interface Drawer {
  on: boolean;
  /** The tool the drawer shows; null: the drawer is closed and the map has the whole width. */
  active: Tool | null;
  open: (tool: Tool) => void;
  toggle: (tool: Tool) => void;
  close: () => void;
  slots: Partial<Record<Tool, HTMLElement>>;
  setSlot: (tool: Tool, element: HTMLElement | null) => void;
}

const DrawerContext = createContext<Drawer | null>(null);

/** Opens a tool of the drawer; null when the drawer is off (the old panels are then where they always were). */
export function useOpenTool(): ((tool: Tool) => void) | null {
  const drawer = useContext(DrawerContext);
  return drawer?.on ? drawer.open : null;
}

/** The tool the drawer shows; null when it is closed, or when there is no drawer. */
export function useActiveTool(): Tool | null {
  const drawer = useContext(DrawerContext);
  return drawer?.on ? drawer.active : null;
}

/** A card that takes the place of a tool's list is read from its top, and the list comes back where it was left. `card`:
 * the one that is open; null: the list. */
export function useCardPlace(tool: Tool, card: string | null, ofPage?: Drawer) {
  const around = useContext(DrawerContext);
  const box = (ofPage ?? around)?.slots[tool];
  const open = useRef(card);
  const left = useRef(0);
  useEffect(() => {
    let height = 0;
    const keep = () => {
      if (!box || open.current !== null) return;
      const shorter = box.scrollHeight < height;
      height = box.scrollHeight;
      if (!shorter) left.current = box.scrollTop; // else the page moved it: the list has just made way for the card
    };
    box?.addEventListener('scroll', keep, { passive: true });
    return () => box?.removeEventListener('scroll', keep);
  }, [box]);
  useLayoutEffect(() => {
    if (open.current === card) return;
    open.current = card;
    if (box) box.scrollTop = card === null ? left.current : 0;
  }, [box, card]);
}

/** true inside the drawer: a tool then fills the drawer's width in the page's flow and does not place itself. */
export function useInDrawer(): boolean {
  return useContext(DrawerContext)?.on ?? false;
}

// Whether the drawer is open now, for code outside React that moves the map (drawerPadding).
let openNow = false;
// Phones: how many pixels higher the map stands than with nothing over its lower half (useMapAboveSheet).
let raised = 0;

// Whether the key of a map of the land stands on this map (MapLegends): the farm is shown beside it, or below it on a phone.
let keyed = false;
export const keyOnMap = (on: boolean) => {
  keyed = on;
};
const KEY_BESIDE_PX = 306; // a wide screen's key, with its edges
const KEY_ASIDE_PX = 280; // the key on the left of a phone held sideways, with its edges
/** A phone too short to hold the farm under the whole key: the key is one line there, with the other maps of the land under it. */
export const shortPhone = () => window.innerWidth < WIDE_PX && window.innerHeight < 700;
/** Where a phone's key ends under the map's name: whole, or one line once a sheet is open. */
const underKey = (oneLine: boolean) => (oneLine ? 148 : shortPhone() ? 226 : 374);

/** What covers the foot of a phone's map: an open sheet or a card (true), a registered parcel's low strip, or nothing of these. */
export type Covered = boolean | 'strip';
const STRIP_PX = 88; // the strip of a parcel that is open (ParcelLines), with its edge
const AROUND_PX = 28; // of its neighbours, on each side: which piece of land it is shows by them
const STRIP_ASIDE_PX = 344; // the strip at the left of a phone held sideways, with its edges
export const sideways = () => window.innerWidth > window.innerHeight;
/** What a parcel's strip covers with all that is known of the parcel under it (`more`): held sideways it stands beside the land. */
export const stripCovers = (more: boolean): Covered => (more && !sideways()) || 'strip';

/** Phones: the open sheet, or the card of a thing on the map, covers the lower half, and a parcel's strip a little; the question
 * box is there otherwise, and under them. */
const roomOnPhone = (covered: Covered) => {
  if (covered === 'strip' && sideways()) return { top: 82, bottom: 126, left: STRIP_ASIDE_PX, right: 80 };
  const around = covered === 'strip' ? AROUND_PX : 0;
  const bottom = covered === 'strip' ? 130 + STRIP_PX + around : covered ? Math.round(window.innerHeight * 0.5) + 90 : 130;
  // held sideways there is no height to give away, but room beside the key and before the zoom buttons
  if (keyed && sideways()) return { top: 20, bottom, left: KEY_ASIDE_PX, right: 70 };
  return { top: (keyed ? underKey(covered !== false) : 70) + around, bottom, left: 20 + around, right: 20 + around };
};

const DOT_PX = 12; // a dot, whole, with its edge
/** Said with a move of the map that only makes room, or shows the land that is open: any other is the reader's own, or Sage's. */
export const OURS = { ours: true };

/** From the middle of a phone's map to the middle of the part above what covers it. */
const halfUp = (covered: Covered) => {
  const [open, whole] = [roomOnPhone(covered), roomOnPhone(false)];
  return (open.bottom - whole.bottom + whole.top - open.top) / 2;
};

/** Room to leave around what the map is moved to show, with the one drawer; null when the drawer is off (the
 * old panels then say their own room). Wide screens: the drawer is beside the map, and at the foot of the map is the
 * question box (AskBar). `covered`: whether something covers a phone's lower half; by itself, whether the sheet is open.
 * To be asked for only to move the map: it is then taken to stand in this room. */
export function drawerPadding(covered: Covered = openNow): { top: number; bottom: number; left: number; right: number } | null {
  if (!WANTED) return null;
  raised = window.innerWidth < WIDE_PX && covered ? halfUp(covered) : 0;
  return room(covered);
}

/** Where the map stands, or would stand once nothing is over a phone's lower half. */
export function standsAt(map: MLMap): CameraOptions {
  const { x, y } = map.project(map.getCenter());
  const center = raised ? map.unproject([x, y - raised]) : map.getCenter();
  return { center, zoom: map.getZoom(), bearing: map.getBearing(), pitch: map.getPitch() };
}

/** How many pixels at the foot of a phone's map the open sheet covers; beside a wide screen's map nothing does. */
export const coveredBelow = () => (openNow && WANTED && window.innerWidth < WIDE_PX ? Math.round(window.innerHeight * 0.5) + 70 : 0);

const room = (covered: Covered) =>
  window.innerWidth < WIDE_PX ? roomOnPhone(covered) : { top: 60, bottom: 96, left: 60, right: keyed ? KEY_BESIDE_PX : 60 };

/** The key of a map of the land comes onto a map that stands already (one switched on in Layers, or shown by Sage): what the key is
 * about, `box`, is moved out from under it when it is seen whole. A reader who has gone closer stays where they are. */
export function useRoomForKey(map: RefObject<MLMap | null>, withKey: boolean, box: Box | null) {
  const had = useRef(withKey);
  const now = useRef(box);
  now.current = box;
  useEffect(() => {
    const came = withKey && !had.current;
    had.current = withKey;
    const m = map.current;
    if (!WANTED || !came || !m) return;
    let next: ReturnType<typeof setTimeout> | undefined;
    const settle = () => {
      if (m.isMoving()) {
        m.once('moveend', wait);
        return;
      }
      if (!now.current) return;
      const [west, south, east, north] = now.current;
      const [from, to] = [m.project([west, north]), m.project([east, south])];
      const { clientWidth: wide, clientHeight: high } = m.getContainer();
      const within = (free: { top: number; bottom: number; left: number; right: number }) =>
        from.x >= free.left && from.y >= free.top && to.x <= wide - free.right && to.y <= high - free.bottom;
      if (!within({ top: 0, bottom: 0, left: 0, right: 0 }) || within(room(openNow))) return;
      m.fitBounds(now.current, { padding: drawerPadding() ?? 0, bearing: m.getBearing(), pitch: m.getPitch(), duration: 500 }, OURS);
    };
    // as in useMapAboveSheet: a move under way arrives first
    const wait = () => {
      next = setTimeout(settle);
    };
    settle();
    return () => {
      clearTimeout(next);
      m.off('moveend', wait);
    };
  }, [map, withKey]);
}

/** Phones: a tool's sheet, or the card of a thing tapped on the map (`over`: which), covers the lower half of the map. What was
 * in the middle goes to the middle of the part above, so the farm stays in view and the next thing on it can be tapped; once
 * nothing is over the map it comes back. `look`: the place whose card is open; as long as it is on the screen, the map goes only
 * as far as keeps it in view. */
export function useMapAboveSheet(map: RefObject<MLMap | null>, over: Tool | 'card' | 'strip' | null, look: [number, number] | null) {
  const [lon, lat] = look ?? [];
  useEffect(() => {
    const m = map.current;
    if (!WANTED || window.innerWidth >= WIDE_PX || !m) return;
    let next: ReturnType<typeof setTimeout> | undefined;
    const settle = () => {
      if (m.isMoving()) {
        m.once('moveend', wait);
        return;
      }
      const covered: Covered = over === 'strip' ? over : over !== null;
      let height = covered ? halfUp(covered) : 0;
      const place = over && lon !== undefined && lat !== undefined ? m.project([lon, lat]) : null;
      if (place && place.x >= 0 && place.x <= window.innerWidth && place.y >= 0 && place.y <= window.innerHeight) {
        const { top, bottom } = roomOnPhone(covered);
        const y = place.y + raised; // with the map not raised
        height = Math.min(Math.max(height, y - (window.innerHeight - bottom)), y - top - DOT_PX);
      }
      const from = raised;
      const up = height - from;
      if (Math.abs(up) < 1) return;
      const easing = (time: number) => {
        const way = time * (2 - time);
        raised = from + way * up; // a finger can stop it before it has arrived
        return way;
      };
      m.panBy([0, up], { duration: 300, easing }, OURS);
      if (!m.isMoving()) raised = height; // where the reader wants no animation it has arrived already
    };
    // A move under way arrives first: a second one would leave the map somewhere between the two. It also ends when another
    // takes its place, and that one is under way only once whoever asked for it has done so.
    const wait = () => {
      next = setTimeout(settle);
    };
    settle();
    return () => {
      clearTimeout(next);
      m.off('moveend', wait);
    };
  }, [map, over, lon, lat]);
  // another map starts with nothing over it
  useEffect(
    () => () => {
      raised = 0;
    },
    [],
  );
}

/** One thing is open at a time: the card of a thing tapped on the map gives way to a piece of land picked, to a line being
 * drawn and, on a phone, to a tool whose sheet would lie over it; it goes with its layer. Ask Sage keeps it: it is what is
 * asked about. */
export function useCardGivesWay(
  close: () => void,
  { tool, land, drawing, gone }: { tool: Tool | null; land: string | null; drawing: boolean; gone: boolean },
) {
  const sheet = WANTED && window.innerWidth < WIDE_PX && tool !== 'sage' ? tool : null;
  useEffect(() => {
    if (sheet) close();
  }, [sheet, close]);
  useEffect(() => {
    if (land) close();
  }, [land, close]);
  useEffect(() => {
    if (drawing || gone) close();
  }, [drawing, gone, close]);
}

// Read once, as the app loads: the router may rewrite the address (dropping ?drawer=1) before a map is shown.
const WANTED = oneDrawerWanted();

/** Whether the page at this address is a map with this rail. */
export function hasMapRail(pathname: string): boolean {
  return WANTED && pathname.startsWith('/project/');
}

export function useMapDrawer(): Drawer {
  const on = WANTED;
  const mayEdit = useMayEdit();
  const [kept, setKept] = useState<Tool | null>(() => {
    // the first time, what the photo tells shows beside it; on a phone the farm is seen first, whole
    const first = window.innerWidth >= WIDE_PX ? 'questions' : null;
    try {
      const last = localStorage.getItem(TOOL_KEY); // "none" is a drawer the reader closed
      return last === 'none' ? null : (TOOLS.find((t) => t.id === last)?.id ?? first);
    } catch {
      return first;
    }
  });
  const active = kept === 'sage' && !mayEdit ? 'questions' : kept; // a viewer has no Ask Sage (MapDrawer)
  openNow = on && active !== null;
  const [slots, setSlots] = useState<Partial<Record<Tool, HTMLElement>>>({});
  const setActive = useCallback((tool: Tool | null) => {
    setKept(tool);
    try {
      localStorage.setItem(TOOL_KEY, tool ?? 'none');
    } catch {
      // private window or blocked storage: the choice lasts for this visit only
    }
  }, []);
  // A slot is registered once and kept: React hands a ref callback null and then the element again on every
  // render, and answering the null by forgetting the slot would render again, without end.
  const setSlot = useCallback((tool: Tool, element: HTMLElement | null) => {
    if (!element) return;
    setSlots((current) => (current[tool] === element ? current : { ...current, [tool]: element }));
  }, []);
  const open = useCallback((tool: Tool) => setActive(tool), [setActive]);
  const close = useCallback(() => setActive(null), [setActive]);
  const toggle = useCallback((tool: Tool) => setActive(active === tool ? null : tool), [setActive, active]);
  return useMemo(() => ({ on, active, open, toggle, close, slots, setSlot }), [on, active, open, toggle, close, slots, setSlot]);
}

export function MapDrawerProvider({ drawer, children }: { drawer: Drawer; children: ReactNode }) {
  return <DrawerContext.Provider value={drawer}>{children}</DrawerContext.Provider>;
}

/** A tool of the map. Drawer on: its content is shown in the drawer under `tool` (kept mounted while another
 * tool shows, so nothing typed or opened is lost). Drawer off: the content is rendered where it stands. A tool that
 * breaks says so in its own place: the map and the other tools go on. */
export function ToolSlot({ tool, children }: { tool: Tool; children: ReactNode }) {
  const drawer = useContext(DrawerContext);
  const content = <ErrorBoundary part={TOOLS.find((t) => t.id === tool)?.label}>{children}</ErrorBoundary>;
  if (!drawer?.on) return content;
  const slot = drawer.slots[tool];
  return slot ? createPortal(content, slot) : null;
}

/** The rail of tools and the one drawer beside the map. Wide screens: a column left of the map. Phones and upright tablets: a bar of
 * the same tools along the bottom and the drawer as a sheet above it, at most half the screen. */
export function MapDrawer({ drawer }: { drawer: Drawer }) {
  const mayEdit = useMayEdit();
  const tools = TOOLS.filter((t) => mayEdit || t.id !== 'sage'); // Sage answers those who work on the map
  const shown = tools.find((t) => t.id === drawer.active) ?? null;
  const rail = useRef<HTMLElement>(null);
  return (
    <div
      className="z-40 flex max-lg:fixed max-lg:inset-x-0 max-lg:bottom-0 max-lg:flex-col-reverse lg:h-screen lg:shrink-0 lg:flex-row"
      data-testid="map-drawer"
    >
      <nav ref={rail} aria-label="Map tools" className={RAIL}>
        <HomeLink />
        {tools.map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            type="button"
            className={railItem(drawer.active === id)}
            aria-pressed={drawer.active === id}
            data-tab={id}
            data-ph-capture-attribute-button={id}
            title={drawer.active === id ? `Close ${label}` : label}
            onClick={() => drawer.toggle(id)}
          >
            <Icon className="size-5" />
            {label}
          </button>
        ))}
      </nav>
      <section
        aria-label={shown ? shown.label : 'Map tools'}
        className={`${shown ? 'flex' : 'hidden'} min-h-0 flex-col border-line bg-canvas text-fg max-lg:max-h-[50vh] max-lg:rounded-t-[18px] max-lg:border-t lg:w-[380px] lg:border-r`}
      >
        <div className="flex shrink-0 items-center justify-between px-4 pt-3 pb-1">
          <h2 className="m-0 text-[17px] font-semibold">{shown?.label}</h2>
          <button
            type="button"
            className="-my-1 -mr-2 flex size-11 cursor-pointer items-center justify-center rounded-full text-fg-muted hover:bg-white/10 hover:text-fg pointer-fine:my-0 pointer-fine:mr-0 pointer-fine:size-9"
            aria-label="Close the drawer"
            title="Close, to see the whole map"
            onClick={() => {
              // the button goes away with the drawer: a keyboard goes on from the tool it was in, not from the page's top
              rail.current?.querySelector<HTMLElement>(`[data-tab=${drawer.active}]`)?.focus();
              drawer.close();
            }}
          >
            <X className="size-4" aria-hidden="true" />
          </button>
        </div>
        {tools.map(({ id, nothing }) => (
          <div
            key={id}
            ref={(element) => drawer.setSlot(id, element)}
            data-tool={id}
            data-nothing={nothing}
            className={`${drawer.active === id ? 'flex' : 'hidden'} min-h-0 grow flex-col gap-3 overflow-y-auto px-3 pb-3 empty:after:px-1 empty:after:text-[13px] empty:after:text-fg-muted empty:after:content-[attr(data-nothing)]`}
          />
        ))}
      </section>
    </div>
  );
}
