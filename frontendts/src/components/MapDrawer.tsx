import { ClipboardList, Layers3, MessageCircle, X } from 'lucide-react';
import { type ComponentType, createContext, type ReactNode, useCallback, useContext, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Link } from 'react-router-dom';
import { IngabeIcon } from '@/components/Brand';
import { useMayEdit } from '@/lib/mayEdit';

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

/** From this width (Tailwind's `lg`) the drawer is a column beside the map; narrower, a sheet over its lower half:
 * a column would leave a tablet held upright a map too narrow to read. */
const WIDE_PX = 1024;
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
  { id: 'layers', label: 'Layers', icon: Layers3, nothing: 'No layers on this map yet.' },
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

/** true inside the drawer: a tool then fills the drawer's width in the page's flow and does not place itself. */
export function useInDrawer(): boolean {
  return useContext(DrawerContext)?.on ?? false;
}

// Whether the drawer is open now, for code outside React that moves the map (drawerPadding).
let openNow = false;

/** Room to leave around what the map is moved to show, with the one drawer; null when the drawer is off (the
 * old panels then say their own room). Wide screens: the drawer is beside the map, and at the foot of the map is the
 * question box (AskBar). Phones: the open sheet covers the lower half, so what is shown is fitted into the part above
 * it; with the sheet closed the question box is there too. */
export function drawerPadding(): { top: number; bottom: number; left: number; right: number } | null {
  if (!WANTED) return null;
  if (window.innerWidth >= WIDE_PX) return { top: 60, bottom: 96, left: 60, right: 60 };
  return { top: 70, bottom: openNow ? Math.round(window.innerHeight * 0.5) + 90 : 130, left: 20, right: 20 };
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
 * tool shows, so nothing typed or opened is lost). Drawer off: the content is rendered where it stands. */
export function ToolSlot({ tool, children }: { tool: Tool; children: ReactNode }) {
  const drawer = useContext(DrawerContext);
  if (!drawer?.on) return <>{children}</>;
  const slot = drawer.slots[tool];
  return slot ? createPortal(children, slot) : null;
}

const tab =
  'flex h-13 w-15 cursor-pointer flex-col items-center justify-center gap-1 rounded-[12px] text-[11px] leading-none font-semibold no-underline';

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
      <nav
        ref={rail}
        aria-label="Map tools"
        className="flex shrink-0 items-center gap-1 border-line bg-panel p-1.5 max-lg:justify-around max-lg:border-t lg:flex-col lg:border-r"
      >
        <Link to="/" className={`${tab} text-fg-soft hover:bg-white/[0.06] hover:text-fg lg:mb-2`} title="All your maps">
          <IngabeIcon className="size-6" />
          Home
        </Link>
        {tools.map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            type="button"
            className={`${tab} ${drawer.active === id ? 'bg-caramel/20 text-caramel' : 'text-fg-soft hover:bg-white/[0.06] hover:text-fg'}`}
            aria-pressed={drawer.active === id}
            data-tab={id}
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
            className="flex size-9 cursor-pointer items-center justify-center rounded-full text-fg-muted hover:bg-white/10 hover:text-fg"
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
