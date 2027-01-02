import { X } from 'lucide-react';
import { type Map as MLMap, Popup } from 'maplibre-gl';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AskCloseLook } from '@/components/AskCloseLook';
import { ToolSlot, useInDrawer, useOpenTool } from '@/components/MapDrawer';
import { useInspectionCloseLooks, useStartInspectionCloseLook } from '@/hooks/useCloseLook';
import { centreOn, type Pin, usePinned } from '@/hooks/usePinned';
import { isPhotoInspectionLayer } from '@/lib/inspectionPhoto';
import type { MapLayer } from '@/lib/types';

// Small numbered marks pinned to the map where a close look was taken of a tower photo: at the place the drone took it (its
// GPS). A pointer resting on one shows its picture; tapping one opens what the close look saw there, said as things for a
// person to check; nothing here is a count. (They were round pictures 46 px wide until 2026-11-23: ten of them hid the
// ground they were pinned to.) A farm photo's places belong to the answer they are part of (FarmCloseLook.tsx).
//
// With the map's one drawer (components/MapDrawer.tsx) the words open in the drawer, beside the map: a pop-up of
// this much text over the photo left nothing of the photo to see.

const FOOTNOTE = 'A close look: not measured. A person checks before anything is counted or acted on.';

interface Bubble extends Pin {
  lines: { label: string; text: string }[];
}

function el(tag: string, className: string, text?: string): HTMLElement {
  const node = document.createElement(tag);
  node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

/** The pop-up fits in the room above its bubble (`room` px): the picture always shows, the words scroll below it. */
function popupContent(b: Bubble, room: number): HTMLElement {
  const box = el('div', 'close-look-pop');
  box.style.maxHeight = `${Math.max(220, room)}px`;
  const img = document.createElement('img');
  img.src = b.picture;
  img.alt = b.title;
  img.loading = 'lazy';
  box.append(img, el('div', 'close-look-pop-title', b.title));
  const list = el('ul', 'close-look-pop-lines');
  for (const line of b.lines.slice(0, 7)) {
    const li = el('li', '');
    li.append(el('b', '', `${line.label}: `), document.createTextNode(line.text));
    list.append(li);
  }
  box.append(list, el('p', 'close-look-pop-note', FOOTNOTE));
  return box;
}

/** What the close look saw at one bubble, in the map's drawer. */
function CloseLookCard({ bubble, onClose }: { bubble: Bubble; onClose: () => void }) {
  return (
    <section
      aria-label="What the close look saw"
      className="order-first flex shrink-0 flex-col gap-2 rounded-[18px] border border-caramel/30 bg-panel p-3 text-fg"
    >
      <div className="flex items-start justify-between gap-2">
        <span className="font-semibold text-[14px] leading-snug">{bubble.title}</span>
        <button
          type="button"
          aria-label="Close the close look"
          onClick={onClose}
          className="flex size-11 shrink-0 pointer-fine:size-8 cursor-pointer items-center justify-center rounded-full text-fg-muted hover:bg-white/10 hover:text-fg"
        >
          <X className="size-4" aria-hidden="true" />
        </button>
      </div>
      <img src={bubble.picture} alt={bubble.title} loading="lazy" className="max-h-56 w-full rounded-[12px] object-cover" />
      <ul className="m-0 flex list-none flex-col gap-1.5 p-0 text-[13px] leading-snug text-fg-soft">
        {bubble.lines.slice(0, 7).map((line) => (
          <li key={`${line.label}|${line.text}`}>
            <b className="text-fg">{line.label}: </b>
            {line.text}
          </li>
        ))}
      </ul>
      <p className="m-0 text-[12px] text-fg-muted">{FOOTNOTE}</p>
    </section>
  );
}

/** The bubbles of one layer on the map, their words in a pop-up above the bubble or, with the drawer, in the drawer. */
function useBubbles(map: MLMap | null, bubbles: Bubble[]) {
  const openTool = useOpenTool();
  const [open, setOpen] = useState<Bubble | null>(null);
  const popup = useRef<Popup | null>(null);
  const show = useCallback(
    (bubble: Bubble) => {
      if (!map) return;
      if (openTool) {
        centreOn(map, bubble);
        setOpen(bubble);
        openTool('questions');
        return;
      }
      // Opens above its bubble; the map first slides the bubble low on the screen, so the pop-up has room above it and
      // stays clear of the chat box and the panels.
      const height = map.getContainer().clientHeight;
      map.easeTo({ center: [bubble.lon, bubble.lat], offset: [0, Math.round(height * 0.3)], duration: 400 });
      popup.current?.remove();
      popup.current = new Popup({ className: 'close-look-popup', closeButton: true, maxWidth: '320px', offset: 18, anchor: 'bottom' })
        .setLngLat([bubble.lon, bubble.lat])
        // The bubble ends 80% down the map; above it go the pop-up's offset, its padding and a margin.
        .setDOMContent(popupContent(bubble, Math.round(height * 0.8) - 110))
        .addTo(map);
    },
    [map, openTool],
  );
  // biome-ignore lint/correctness/useExhaustiveDependencies: other bubbles, and the open one's pop-up is gone
  useEffect(
    () => () => {
      popup.current?.remove();
    },
    [map, bubbles],
  );
  // the bubbles changed (another photo, a new close look): what was open may no longer be one of them
  const still = open && bubbles.some((b) => b.key === open.key) ? open : null;
  usePinned(map, bubbles, show, still?.key);
  if (!still) return null;
  return (
    <ToolSlot tool="questions">
      <CloseLookCard bubble={still} onClose={() => setOpen(null)} />
    </ToolSlot>
  );
}

/** Under the questions in the drawer: the button that asks for a close look, or that one is on its way. */
function AskInDrawer(props: Parameters<typeof AskCloseLook>[0]) {
  if (!useInDrawer()) return null;
  return (
    <ToolSlot tool="questions">
      <div className="order-last px-1 pt-1">
        <AskCloseLook {...props} />
      </div>
    </ToolSlot>
  );
}

const WORRY: Record<string, string> = {
  structure: 'Steel',
  theft_tampering: 'Site',
  alignment: 'Antennas',
  equipment: 'Equipment',
  damage: 'Damage',
  hot_spots: 'Heat',
  obstruction_light: 'Light',
  surroundings: 'Around',
};

function InspectionBubbles({ map, layerId }: { map: MLMap | null; layerId: string }) {
  const looks = useInspectionCloseLooks(layerId);
  const start = useStartInspectionCloseLook(layerId);
  const bubbles = useMemo<Bubble[]>(
    () =>
      (looks.data?.photos ?? []).map((p) => ({
        key: p.sha256,
        lon: p.lon,
        lat: p.lat,
        picture: p.url,
        badge: p.flags.length ? String(p.flags.length) : null,
        title: `${p.filename} · where the drone took it`,
        lines: [
          ...p.flags.map((f) => ({ label: 'Check', text: f })),
          ...p.seen.filter((w) => w.id === 'structure' || w.id === 'damage').map((w) => ({ label: WORRY[w.id], text: w.answer })),
        ],
      })),
    [looks.data],
  );
  const card = useBubbles(map, bubbles);
  const { whole = false, photos = [], running = false } = looks.data ?? {};
  return (
    <>
      {card}
      {(running || (whole && photos.length === 0)) && <AskInDrawer working={running} start={start} of="these photos" />}
    </>
  );
}

/** Close-look bubbles for the photo inspections shown on the map. */
export function CloseLookBubbles({ map, layers, hiddenLayerIDs }: { map: MLMap | null; layers: MapLayer[]; hiddenLayerIDs: string[] }) {
  return layers
    .filter((l) => isPhotoInspectionLayer(l) && !hiddenLayerIDs.includes(l.id))
    .map((l) => <InspectionBubbles key={l.id} map={map} layerId={l.id} />);
}
