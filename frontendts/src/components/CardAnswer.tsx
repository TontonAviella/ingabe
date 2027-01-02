import {
  BookOpen,
  Camera,
  Check,
  ChevronRight,
  CircleDashed,
  Download,
  EyeOff,
  Hammer,
  LoaderCircle,
  MessageCircle,
  Plane,
  X,
} from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { Fold } from '@/components/Fold';
import { drawerPadding, useInDrawer } from '@/components/MapDrawer';
import { Trouble } from '@/components/Trouble';
import { useCardFocus } from '@/hooks/useCardFocus';
import type { AnswerDownload, AnswerItem, AnswerProgress, AnswerTerm, AskSage, CardAnswerCore } from '@/lib/cardAnswer';
import { useMayEdit } from '@/lib/mayEdit';

// The pieces every card panel over the map shares: the drone photo cards (DroneCards.tsx) and the tower cards
// (towers/TowerCards.tsx). Everything shown comes from the server; these only lay it out.

export const PANEL_FONT = "-apple-system, BlinkMacSystemFont, 'SF Pro Text', 'Helvetica Neue', system-ui, sans-serif";

// On phones the panel is a sheet over the lower part of the map, above the chat box. On larger screens it
// stops 280px above the bottom: the chat box and Sage's reply above it take about 260px there.
const PHONE_SHEET_SHARE = 0.52;

/** Room the panel takes on the map, so what an answer points at stays in view beside or above it. */
export function panelPadding() {
  const beside = drawerPadding(); // the one drawer is beside the map, not on it
  if (beside) return beside;
  return window.innerWidth >= 640
    ? { top: 70, bottom: 170, left: 60, right: 440 }
    : { top: 70, bottom: Math.round(window.innerHeight * PHONE_SHEET_SHARE) + 110, left: 20, right: 20 };
}

/** Shift that puts a point in the middle of the free part of the map. An offset, not `padding`: padding given to
 * flyTo stays on the map and adds to the next fitBounds, which then cannot fit on a phone and does nothing. */
export function panelOffset(): [number, number] {
  const p = panelPadding();
  return [(p.left - p.right) / 2, (p.top - p.bottom) / 2];
}

/** The icon for a card's status; null for a status this panel has no icon for. */
export function StatusIcon({ status }: { status: string }) {
  switch (status) {
    case 'ready':
      return <Check className="size-3.5 text-caramel" strokeWidth={2.5} />;
    case 'partly':
      return <CircleDashed className="size-3.5 text-caramel" strokeWidth={2.5} />;
    case 'needs_flight':
      return <Plane className="size-3.5 text-fg-muted" strokeWidth={2.2} />;
    case 'needs_camera':
      return <Camera className="size-3.5 text-fg-muted" strokeWidth={2.2} />;
    case 'cant_tell':
      return <EyeOff className="size-3.5 text-fg-muted" strokeWidth={2.2} />;
    case 'to_build':
      return <Hammer className="size-3.5 text-fg-subtle" strokeWidth={2.2} />;
    case 'learn':
      return <BookOpen className="size-3.5 text-caramel" strokeWidth={2.2} />;
    case 'working':
      return <LoaderCircle className="size-3.5 text-caramel animate-spin" strokeWidth={2.5} />;
    default:
      return null;
  }
}

/** An answer that could not be had: why, and the way back to the list. */
export function NoAnswer({ card, why, back, onBack }: { card: string; why: string; back: string; onBack: () => void }) {
  const start = useCardFocus<HTMLButtonElement>('answer', card);
  return (
    <div className="flex flex-col gap-3 py-4">
      <Trouble className="text-[15px]">{why}</Trouble>
      <button
        ref={start}
        type="button"
        onClick={onBack}
        className="min-h-11 cursor-pointer self-start text-[14px] font-semibold text-caramel pointer-fine:min-h-9"
      >
        {back}
      </button>
    </div>
  );
}

/** One card of a deck: its status line, its question and a one-line preview of the answer. */
export function CardButton({
  card,
  status,
  title,
  preview,
  onClick,
}: {
  /** Its id: the answer finds its way back to this button by it. */
  card: string;
  status: React.ReactNode;
  title: string;
  preview: string;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      data-answer={card}
      data-ph-capture-attribute-button={card}
      onClick={onClick}
      className="w-full text-left flex flex-col gap-1.5 rounded-[18px] bg-raised border border-line px-4 py-3.5 hover:border-caramel/50 focus-visible:outline-2 focus-visible:outline-caramel transition-colors cursor-pointer"
    >
      {status}
      <span className="text-[17px] font-bold leading-snug tracking-[-0.01em] text-fg">{title}</span>
      <span className="text-[14px] leading-snug text-fg-muted">{preview}</span>
    </button>
  );
}

function SureBars({ bars }: { bars: number }) {
  return (
    <span className="flex gap-[3px]" aria-hidden="true">
      {[1, 2, 3].map((i) => (
        <span key={i} className={`h-4 w-[6px] rounded-[3px] ${i <= bars ? 'bg-caramel' : 'bg-fg/20'}`} />
      ))}
    </span>
  );
}

export function AskSageChips({ asks, onAsk, label }: { asks: AskSage[]; onAsk: (prompt: string) => void; label: string }) {
  const mayEdit = useMayEdit();
  if (asks.length === 0 || !mayEdit) return null;
  return (
    <div className="flex flex-col gap-2">
      <span className="text-[13px] font-semibold text-fg-muted">{label}</span>
      <div className="flex flex-col gap-1.5">
        {asks.map((ask) => (
          <button
            key={ask.label}
            type="button"
            title={ask.prompt}
            onClick={() => onAsk(ask.prompt)}
            className="flex items-center gap-2.5 min-h-11 px-3.5 rounded-[14px] text-left text-[14px] font-semibold text-fg bg-caramel/[0.1] border border-caramel/35 hover:bg-caramel/[0.18] cursor-pointer"
          >
            <MessageCircle className="size-4 shrink-0 text-caramel" />
            <span className="leading-snug">{ask.label}</span>
          </button>
        ))}
      </div>
    </div>
  );
}

function Progress({ progress }: { progress: AnswerProgress }) {
  const share = progress.parts ? progress.done / progress.parts : 0;
  return (
    <div className="flex flex-col gap-1.5" role="status">
      <div className="h-1.5 rounded-full bg-white/10 overflow-hidden">
        <div className="h-full rounded-full bg-caramel transition-[width] duration-700" style={{ width: `${Math.max(4, share * 100)}%` }} />
      </div>
      <span className="text-[12px] text-fg-muted tabular-nums">
        Part {progress.done} of {progress.parts}
        {progress.minutes_left !== null && ` · about ${progress.minutes_left} min left`}
      </span>
    </div>
  );
}

/** What tapping a place does: the panel's own action when it has one for the item (a tower photo opens on the marking
 * screen), else flying to the item's position. An item with neither (no position: never flown to 0, 0) has none. */
function itemAction(
  item: AnswerItem,
  onGoTo: (lon: number, lat: number) => void,
  openItem?: (item: AnswerItem) => (() => void) | null,
): (() => void) | null {
  const open = openItem?.(item);
  if (open) return open;
  const { lon, lat } = item;
  return lon !== null && lat !== null ? () => onGoTo(lon, lat) : null;
}

function ItemRow({ item }: { item: AnswerItem }) {
  return (
    <>
      {item.picture && (
        <img
          src={item.picture}
          alt={`What the vision model saw of ${item.title}`}
          loading="lazy"
          className="size-14 shrink-0 rounded-[10px] object-cover border border-white/10 bg-raised"
        />
      )}
      <span className="flex flex-col flex-1 min-w-0">
        <span className="text-[15px] font-semibold text-fg">{item.title}</span>
        <span className="text-[13px] leading-snug text-fg-muted tabular-nums">{item.detail}</span>
      </span>
    </>
  );
}

/** An answer's first sentence, which is said large, and the rest of it. */
function firstSentence(what: string): [string, string] {
  const end = what.search(/[.!?]\s+(?=[A-Z0-9])/);
  return end < 0 ? [what, ''] : [what.slice(0, end + 1), what.slice(end + 1).trim()];
}

/** What an answer says, its first sentence large, and how far the work on it is. */
export function AnswerSaid({ what, progress = null }: { what: string; progress?: AnswerProgress | null }) {
  const [first, rest] = firstSentence(what);
  return (
    <div className="flex flex-col gap-2">
      <p className="m-0 text-[21px] font-bold leading-[1.25] tracking-[-0.012em] text-fg">{first}</p>
      {rest && <p className="m-0 text-[15px] leading-snug text-fg-soft">{rest}</p>}
      {progress && <Progress progress={progress} />}
    </div>
  );
}

/** The body of every answer: the answer itself in one large sentence, what shows it (`children`: a list, a legend), the
 * places to go, what to do, and how sure it is. Why it matters and the rest of the reasons open on a tap.
 * `openItem` gives a panel's own action for a place (see itemAction). */
export function AnswerBody({
  answer,
  onGoTo,
  openItem,
  children,
}: {
  answer: CardAnswerCore;
  onGoTo: (lon: number, lat: number) => void;
  openItem?: (item: AnswerItem) => (() => void) | null;
  children?: React.ReactNode;
}) {
  const { how_sure: sure } = answer;
  const [reason, ...otherReasons] = sure.because;
  return (
    <div className="flex flex-col gap-4">
      <AnswerSaid what={answer.what} progress={answer.progress} />
      {children}
      {answer.items.length > 0 && (
        <div className="flex flex-col">
          <span className="pb-1 text-[14px] font-semibold text-fg">Go here first</span>
          {answer.items.map((item) => {
            // One photo can be listed twice (once per part), so the id alone is not a key.
            const key = `${item.id} ${item.detail}`;
            const action = itemAction(item, onGoTo, openItem);
            return action ? (
              <button
                key={key}
                type="button"
                onClick={action}
                className="flex min-h-11 cursor-pointer items-center justify-between gap-3 rounded-[10px] px-2 py-1.5 text-left hover:bg-white/[0.06]"
              >
                <ItemRow item={item} />
                <ChevronRight className="size-4 shrink-0 text-fg-muted" />
              </button>
            ) : (
              <div key={key} className="flex min-h-11 items-center justify-between gap-3 px-2 py-1.5">
                <ItemRow item={item} />
              </div>
            );
          })}
        </div>
      )}
      {answer.facts.length > 0 && (
        <div className="flex flex-col">
          {answer.facts.map((fact) => (
            <div key={fact.label} className="flex justify-between gap-3 py-1 text-[14px]">
              <span className="text-fg-muted">{fact.label}</span>
              <span className="font-semibold text-fg text-right tabular-nums">{fact.value}</span>
            </div>
          ))}
        </div>
      )}
      <div className="flex flex-col gap-1">
        <span className="text-[14px] font-semibold text-fg">What to do</span>
        <p className="m-0 text-[14px] leading-snug text-fg-soft">{answer.todo}</p>
      </div>
      <div className="flex flex-col gap-1">
        <span className="flex items-center gap-2 text-[14px] font-semibold text-fg">
          How sure: {sure.label.toLowerCase()}
          <SureBars bars={sure.bars} />
        </span>
        {reason && <p className="m-0 text-[14px] leading-snug text-fg-soft">{reason}</p>}
        <Fold label="More about this answer">
          {otherReasons.length > 0 && (
            <ul className="m-0 flex list-disc flex-col gap-1 pl-4">
              {otherReasons.map((other) => (
                <li key={other}>{other}</li>
              ))}
            </ul>
          )}
          {sure.surer && <p>To be surer: {sure.surer}</p>}
          <p>{answer.why}</p>
        </Fold>
      </div>
    </div>
  );
}

export function AnswerDownloads({ downloads }: { downloads: AnswerDownload[] }) {
  if (downloads.length === 0) return null;
  return (
    <div className="flex flex-col gap-2">
      <span className="text-[13px] font-semibold text-fg-muted">Take it with you</span>
      <div className="flex flex-wrap gap-2">
        {downloads.map((d) => (
          <a
            key={d.href}
            href={d.href}
            download
            className="inline-flex items-center gap-1.5 min-h-11 pointer-fine:min-h-9 px-3.5 rounded-full text-[13px] font-semibold bg-white/[0.06] text-fg border border-white/10 hover:bg-white/10 no-underline"
          >
            <Download className="size-3.5 text-caramel" />
            {d.label}
          </a>
        ))}
      </div>
    </div>
  );
}

/** The words an answer uses, each opening a plain explanation. */
export function AnswerTerms({ terms }: { terms: AnswerTerm[] }) {
  const [openTerm, setOpenTerm] = useState<string | null>(null);
  const termRef = useRef<HTMLDivElement>(null);
  const term = terms.find((t) => t.id === openTerm);
  useEffect(() => {
    if (openTerm) termRef.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }, [openTerm]);
  if (terms.length === 0) return null;
  return (
    <div className="flex flex-col gap-2">
      <span className="text-[13px] font-semibold text-fg-muted">Words in this answer</span>
      <div className="flex flex-wrap gap-2">
        {terms.map((t) => (
          <button
            key={t.id}
            type="button"
            aria-expanded={openTerm === t.id}
            onClick={() => setOpenTerm(openTerm === t.id ? null : t.id)}
            className={`min-h-11 pointer-fine:min-h-9 px-3.5 rounded-full text-[13px] font-semibold border cursor-pointer ${
              openTerm === t.id ? 'bg-fg text-panel border-transparent' : 'bg-white/[0.06] text-fg border-white/10 hover:bg-white/10'
            }`}
          >
            {t.word}
          </button>
        ))}
      </div>
      {term && (
        <div ref={termRef} className="flex flex-col gap-2 rounded-[16px] bg-caramel/[0.12] border border-caramel/30 px-4 py-3">
          <span className="text-[15px] font-bold text-fg">{term.word}</span>
          <p className="m-0 text-[14px] leading-snug text-fg">{term.simple}</p>
          <p className="m-0 text-[14px] leading-snug text-fg-soft">
            <span className="font-semibold">Why it helps you: </span>
            {term.why}
          </p>
        </div>
      )}
    </div>
  );
}

/** Whether a panel of cards is hidden, and how to hide or show it: kept per panel, in this browser.
 *
 * In the map's one drawer a panel is never hidden by itself: the drawer holds it and closes it. A "hidden" saved before
 * the drawer existed does not count there. It did until 2026-12-21, and with no button left to undo it, every answer was
 * read in the drawer and none was ever drawn on the photo. */
export function useCollapsed(key: string): [boolean, (collapsed: boolean) => void] {
  const inDrawer = useInDrawer();
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return localStorage.getItem(key) === '1';
    } catch {
      return false;
    }
  });
  const save = (value: boolean) => {
    setCollapsed(value);
    try {
      localStorage.setItem(key, value ? '1' : '0');
    } catch {
      /* private window: the choice holds for this session */
    }
  };
  return [collapsed && !inDrawer, save];
}

/** A question the hidden panel shows on its button, so the reader sees what is waiting before opening it. */
export type PanelTeaser = { id: string; text: string };

const TEASER_SECONDS = 6;
const TEASER_ROUNDS = 3;

/** The button that brings a hidden panel back. It says what is waiting (collapsedLabel) and shows one real question at
 * a time (teasers), changing every few seconds for a few rounds and then holding still, so it catches the eye when the
 * map opens without nagging all day. A click opens the question it shows. */
function CollapsedPanelButton({
  label,
  teasers,
  onTeaser,
  onOpen,
  className,
}: {
  label: string;
  teasers: PanelTeaser[];
  onTeaser?: (id: string) => void;
  onOpen: () => void;
  className: string;
}) {
  const [shown, setShown] = useState(0);
  const [paused, setPaused] = useState(false);
  const rounds = teasers.length > 1 ? teasers.length * TEASER_ROUNDS : 0;

  useEffect(() => {
    if (paused || shown >= rounds - 1) return;
    if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
    const timer = window.setTimeout(() => setShown((n) => n + 1), TEASER_SECONDS * 1000);
    return () => window.clearTimeout(timer);
  }, [paused, shown, rounds]);

  const teaser = teasers.length ? teasers[shown % teasers.length] : null;
  return (
    <button
      type="button"
      onClick={() => (teaser && onTeaser ? onTeaser(teaser.id) : onOpen())}
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
      onFocus={() => setPaused(true)}
      onBlur={() => setPaused(false)}
      aria-label={teaser ? `${label}: ${teaser.text}` : label}
      style={{ fontFamily: PANEL_FONT }}
      className={`${className} group flex items-center gap-3 max-w-[min(340px,calc(100%-2rem))] min-h-11 py-2 pl-3.5 pr-2.5 rounded-[20px] bg-canvas/90 backdrop-blur-xl border border-caramel/40 text-left text-fg shadow-[0_10px_28px_rgba(0,0,0,0.45)] hover:border-caramel/80 cursor-pointer`}
    >
      <span className="relative flex size-2.5 shrink-0" aria-hidden="true">
        <span className="absolute inline-flex size-full rounded-full bg-caramel opacity-70 motion-safe:[animation:ping_1s_cubic-bezier(0,0,0.2,1)_3_forwards]" />
        <span className="relative inline-flex size-2.5 rounded-full bg-caramel" />
      </span>
      <span className="flex min-w-0 flex-col">
        <span className="text-[11.5px] font-bold uppercase tracking-[0.07em] text-caramel">{label}</span>
        {teaser && (
          <span
            key={teaser.id}
            className="line-clamp-2 text-[14px] font-semibold leading-snug motion-safe:animate-in motion-safe:fade-in motion-safe:duration-500"
          >
            {teaser.text}
          </span>
        )}
      </span>
      <ChevronRight className="size-4 shrink-0 text-caramel transition-transform group-hover:translate-x-0.5" aria-hidden="true" />
    </button>
  );
}

/** The panel over the map that holds a deck of cards, or the button that brings it back when hidden. */
export function CardsPanel({
  ariaLabel,
  heading,
  hideLabel,
  collapsed,
  collapsedLabel,
  teasers = [],
  onTeaser,
  onCollapsedChange,
  historyOpen,
  belowChatsButton = false,
  children,
}: {
  ariaLabel: string;
  /** A small label above the content; left out when the content's own title says what the panel is. */
  heading?: string;
  hideLabel: string;
  collapsed: boolean;
  /** What is waiting, on the button while the panel is hidden ("4 answers ready"). */
  collapsedLabel: string;
  /** Questions the hidden panel's button shows one at a time; clicking it calls onTeaser with the one shown. */
  teasers?: PanelTeaser[];
  onTeaser?: (id: string) => void;
  onCollapsedChange: (collapsed: boolean) => void;
  /** "Previous chats" is open; below xl it covers the right side of the map, so the panel steps aside. */
  historyOpen: boolean;
  /** The chats panel is hidden and its "Chats" button holds the top-right corner on wide screens, so the panel sits
   * below it there, as it does on narrow screens (below the chat-history button). */
  belowChatsButton?: boolean;
  children: React.ReactNode;
}) {
  const inDrawer = useInDrawer();
  // Full class names, so Tailwind finds them in the source.
  const buttonTop = belowChatsButton ? 'top-16' : 'top-16 xl:top-4';
  const panelTop = belowChatsButton ? 'sm:top-16' : 'sm:top-16 xl:top-4 xl:max-h-[calc(100%-280px)]';
  if (inDrawer) {
    // In the map's one drawer the panel is not placed and not folded away: the drawer holds it and closes it.
    return (
      <section aria-label={ariaLabel} style={{ fontFamily: PANEL_FONT }} className="flex flex-col text-fg">
        {heading && <span className="px-1 pb-2 text-[12px] font-semibold uppercase tracking-[0.08em] text-caramel">{heading}</span>}
        <div className="px-1">{children}</div>
      </section>
    );
  }
  if (collapsed) {
    return (
      <CollapsedPanelButton
        label={collapsedLabel}
        teasers={teasers}
        onTeaser={onTeaser}
        onOpen={() => onCollapsedChange(false)}
        className={`absolute ${buttonTop} right-4 sm:right-14 z-30 ${historyOpen ? 'max-xl:hidden' : ''}`}
      />
    );
  }
  return (
    <section
      aria-label={ariaLabel}
      style={{ fontFamily: PANEL_FONT }}
      className={`absolute z-30 inset-x-2 bottom-[100px] max-h-[52vh] sm:inset-auto sm:bottom-auto ${panelTop} sm:right-14 sm:w-[372px] sm:max-h-[calc(100%-328px)] flex flex-col rounded-[26px] bg-canvas/[0.9] backdrop-blur-2xl border border-line shadow-2xl text-fg ${historyOpen ? 'max-xl:hidden' : ''}`}
    >
      <div className={`flex items-center px-5 pt-4 pb-1 ${heading ? 'justify-between' : 'absolute top-0 right-0 z-10 px-3 pt-3'}`}>
        {heading && <span className="text-[12px] font-semibold uppercase tracking-[0.08em] text-caramel">{heading}</span>}
        <button
          type="button"
          aria-label={hideLabel}
          onClick={() => onCollapsedChange(true)}
          className="flex size-11 items-center pointer-fine:size-8 justify-center rounded-full text-fg-muted hover:bg-white/10 hover:text-fg cursor-pointer"
        >
          <X className="size-4" aria-hidden="true" />
        </button>
      </div>
      {/* The bottom edge fades, so a list that goes on reads as one to scroll, not as cut off. */}
      <div
        className={`overflow-y-auto px-5 pb-6 ${heading ? 'pt-1' : 'pt-5'} [mask-image:linear-gradient(to_bottom,black_calc(100%-28px),transparent)]`}
      >
        {children}
      </div>
    </section>
  );
}
