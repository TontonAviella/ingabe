import * as DialogPrimitive from '@radix-ui/react-dialog';
import { useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, Check, ChevronLeft, ChevronRight, LoaderCircle, ScanSearch, Trash2, Undo2, X } from 'lucide-react';
import { useCallback, useEffect, useReducer, useRef, useState } from 'react';
import { AskCloseLook } from '@/components/AskCloseLook';
import { AskSageBox } from '@/components/AskSageBox';
import { PANEL_FONT } from '@/components/CardAnswer';
import { SageAnswerHere, type SageLink } from '@/components/SageReply';
import { BOX_STYLE, type BoxKind, type CanvasBox, type CanvasTool, PhotoCanvas } from '@/components/towers/PhotoCanvas';
import { rememberAsked, useOthersAsked } from '@/hooks/useAskedQuestions';
import { usePhotoCloseLook, useStartPhotoCloseLook } from '@/hooks/useCloseLook';
import { useTowerRole } from '@/hooks/useTowerRole';
import {
  photosToCheckNow,
  towerBase,
  useFindTheRest,
  usePhotoQuestions,
  usePhotoWork,
  useSaveMarks,
  useSaveReview,
  useTowerCardAnswer,
  useTrace,
} from '@/hooks/useTowers';
import { dayMonthYear } from '@/lib/dates';
import {
  countedInside,
  countedWords,
  type DeckItem,
  deckOf,
  litParts,
  missedByModel,
  PART_COLOR,
  scoreWords,
  suggestedLine,
  unanswered,
} from '@/lib/photoCheck';
import { type Box, type Point, sameBox } from '@/lib/photoView';
import { askAgainIn, serverIsAway } from '@/lib/serverAway';
import {
  type CloseLookRegion,
  type CountedPart,
  type InspectionPhoto,
  type PartLabel,
  type PartWork,
  type PhotoCloseLook,
  type PhotoQuestion,
  TOWER_AUDIENCES,
  TOWER_PARTS,
  type TowerAudience,
  type TowerPart,
  type Traced,
} from '@/lib/towerContract';
import {
  countLine,
  emptyPhotoDraft,
  jobState,
  MARKS_TO_FIND,
  marksPayload,
  maySaveReview,
  nextUndecided,
  type PhotoAction,
  photoReducer,
  photoToOpen,
  reviewPayload,
  undecided,
  unsavedOtherParts,
} from '@/lib/towerReview';

// The photo screen of an inspection. It opens on the inspection's questions, each saying what this photo can tell;
// a question lights up its parts on the photo. "What is on the tower" is where the work is: each suggestion of the
// trained models is shown zoomed in and answered Yes or No (kept as it is answered), then parts the models missed
// are tapped and traced, then the photo's count is the server's. Parts the models do not find by themselves (maize
// with the example finder, bolts on a close-up) are marked first, then found and checked. The server owns every
// count and every word about the inspection; this screen never adds anything up.

const BUTTON =
  'inline-flex items-center justify-center gap-1.5 min-h-11 pointer-fine:min-h-10 px-3.5 rounded-full text-[14px] font-semibold cursor-pointer disabled:opacity-50 disabled:cursor-default';
const PRIMARY = `${BUTTON} bg-caramel text-panel hover:bg-caramel-hi`;
const SECONDARY = `${BUTTON} bg-white/[0.07] text-fg border border-white/10 hover:bg-white/[0.12]`;
const SMALL =
  'inline-flex items-center gap-1 min-h-11 pointer-fine:min-h-9 px-3 rounded-full text-[13px] font-bold shadow-lg cursor-pointer';
const BIG =
  'inline-flex items-center justify-center gap-2 min-h-12 rounded-[14px] text-[16px] font-bold cursor-pointer disabled:opacity-50';
const LINK = 'bg-transparent border-0 p-0 text-[13px] text-fg-muted underline underline-offset-[3px] hover:text-fg cursor-pointer';
const EYEBROW = 'text-[11px] font-bold uppercase tracking-[0.12em] text-caramel';
const ALERT = 'm-0 rounded-[12px] bg-bad/10 border border-bad/50 px-3 py-2 text-[14px] text-fg';

/** How a question's status looks. Caramel only where the reader has something to do (or it is being worked on);
 * every other state is one quiet pill, and a ready answer shows none: ready is the normal case. */
const PILL: Record<string, string> = {
  needs_check: 'bg-caramel text-canvas',
  working: 'border border-caramel/50 text-caramel-hi',
  cant_tell: 'border border-line text-fg-muted',
};

function takenLine(photo: InspectionPhoto): string | null {
  if (!photo.taken_at) return null;
  const when = new Date(photo.taken_at);
  // the time of day adds nothing here
  return `Taken ${Number.isNaN(when.getTime()) ? photo.taken_at : dayMonthYear(when)}`;
}

function Pill({ status, label }: { status: string; label: string }) {
  if (!label || status === 'ready') return null;
  return (
    <span className={`shrink-0 whitespace-nowrap rounded-full px-2 py-[3px] text-[11px] font-bold ${PILL[status] ?? PILL.cant_tell}`}>
      {label}
    </span>
  );
}

function Dot({ part }: { part: TowerPart }) {
  return <span className="inline-block size-2.5 shrink-0 rounded-[3px]" style={{ background: PART_COLOR[part] }} />;
}

/** A part zoomed in, with its outline (or box, or a ring on its point), drawn from the photo itself. */
function PartCrop({
  url,
  part,
  box,
  outline,
  point,
  useBox = false,
}: {
  url: string;
  part: TowerPart;
  box: Box;
  outline?: number[][][];
  /** Marked by a ring instead of its box: a part without an outline. */
  point?: Point;
  useBox?: boolean;
}) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const canvas = ref.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const W = 640;
    const H = 480;
    canvas.width = W;
    canvas.height = H;
    const [x0, y0, x1, y1] = box;
    let cw = (x1 - x0) * 1.9;
    let ch = (y1 - y0) * 1.9;
    if (cw / ch > W / H) ch = (cw * H) / W;
    else cw = (ch * W) / H;
    const cx = (x0 + x1) / 2 - cw / 2;
    const cy = (y0 + y1) / 2 - ch / 2;
    const k = W / cw;
    const img = new Image();
    img.onload = () => {
      ctx.fillStyle = '#000';
      ctx.fillRect(0, 0, W, H);
      ctx.drawImage(img, cx, cy, cw, ch, 0, 0, W, H);
      ctx.lineJoin = 'round';
      ctx.lineWidth = 4;
      ctx.strokeStyle = PART_COLOR[part];
      ctx.fillStyle = `${PART_COLOR[part]}22`;
      if (point) {
        ctx.beginPath();
        ctx.arc((point[0] - cx) * k, (point[1] - cy) * k, 22, 0, 2 * Math.PI);
        ctx.stroke();
        return;
      }
      const shapes =
        !useBox && outline?.length
          ? outline
          : [
              [
                [x0, y0],
                [x1, y0],
                [x1, y1],
                [x0, y1],
              ],
            ];
      for (const poly of shapes) {
        ctx.beginPath();
        poly.forEach(([x, y], i) => (i ? ctx.lineTo((x - cx) * k, (y - cy) * k) : ctx.moveTo((x - cx) * k, (y - cy) * k)));
        ctx.closePath();
        ctx.fill();
        ctx.stroke();
      }
    };
    img.src = url;
  }, [url, part, box, outline, point, useBox]);
  return (
    <canvas
      ref={ref}
      aria-label="The part, zoomed in"
      className="block aspect-[4/3] w-full rounded-[14px] border border-white/10 bg-black"
    />
  );
}

/** "New": the answer changed since this reader last looked. */
function NewMark() {
  return (
    <span className="mr-1.5 inline-block rounded-full bg-caramel px-1.5 py-px align-[1px] text-[10.5px] font-bold uppercase tracking-[0.04em] text-panel">
      New
    </span>
  );
}

function ReaderSwitch({ audience, onChange }: { audience: TowerAudience; onChange: (a: TowerAudience) => void }) {
  return (
    <div className="inline-grid grid-cols-3 gap-[2px] rounded-[10px] bg-raised p-[3px]" role="group" aria-label="Reading as">
      {TOWER_AUDIENCES.map(({ id, label }) => (
        <button
          key={id}
          type="button"
          aria-pressed={audience === id}
          onClick={() => onChange(id)}
          className={`rounded-[8px] px-2.5 py-1 text-[12.5px] cursor-pointer ${
            audience === id ? 'bg-raised font-bold text-fg' : 'font-semibold text-fg-muted hover:text-fg'
          }`}
        >
          {label}
        </button>
      ))}
    </div>
  );
}

type View = { kind: 'questions' } | { kind: 'question'; id: string } | { kind: 'check' } | { kind: 'part'; part: TowerPart };
type Step = 'check' | 'extra' | 'missed' | 'done';

/** Which of the close look's worries answers each question of the photo screen. */
const WORRY_OF: Record<string, string> = {
  equipment: 'equipment',
  defects: 'structure',
  changes: 'theft_tampering',
  alignment: 'alignment',
  damage: 'damage',
  hot_spots: 'hot_spots',
  obstruction_light: 'obstruction_light',
  surroundings: 'surroundings',
};
/** The questions whose close look shows its close-ups. */
const CLOSE_UPS_FOR = new Set(['defects', 'damage', 'obstruction_light', 'surroundings', 'changes']);
const CLOSE_LOOK_NOTE = 'A close look: not measured. A person checks before anything is counted or acted on.';

const boxArea = ([x0, y0, x1, y1]: Box) => (x1 - x0) * (y1 - y0);
/** Where a counted part is shown: its outline's box, or a square around its point when it has no outline. */
const missedBox = (c: CountedPart): Box =>
  c.check === null ? c.box : [c.point[0] - 80, c.point[1] - 80, c.point[0] + 80, c.point[1] + 80];
// The close look's parts a person answered No on this device (per photo), not asked again.
const skippedKey = (layerId: string, sha256: string) => `close-look-skipped:${layerId}:${sha256}`;
function readSkipped(layerId: string, sha256: string): Set<string> {
  try {
    return new Set(JSON.parse(localStorage.getItem(skippedKey(layerId, sha256)) ?? '[]') as string[]);
  } catch {
    return new Set();
  }
}
function keepSkipped(layerId: string, sha256: string, keys: Set<string>) {
  try {
    localStorage.setItem(skippedKey(layerId, sha256), JSON.stringify([...keys]));
  } catch {
    // Not kept on this device: asked again next time.
  }
}

/** A part of the photo, cut out and shown larger. */
function RegionCrop({ url, region }: { url: string; region: CloseLookRegion }) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const canvas = ref.current;
    const ctx = canvas?.getContext('2d');
    if (!canvas || !ctx) return;
    const [x0, y0, x1, y1] = region.box;
    const W = 640;
    const H = Math.max(1, Math.round((W * (y1 - y0)) / Math.max(1, x1 - x0)));
    canvas.width = W;
    canvas.height = Math.min(H, 640);
    const img = new Image();
    img.onload = () => ctx.drawImage(img, x0, y0, x1 - x0, y1 - y0, 0, 0, W, canvas.height);
    img.src = url;
  }, [url, region]);
  return (
    <canvas ref={ref} aria-label={`Close-up: ${region.name}`} className="block w-full rounded-[12px] border border-white/10 bg-black" />
  );
}

function CloseLookBlock({
  look,
  start,
  questionId,
  url,
}: {
  look: PhotoCloseLook | undefined;
  start: ReturnType<typeof useStartPhotoCloseLook>;
  questionId: string;
  url: string;
}) {
  if (!look || look.status === 'off') return null;
  if (look.status === 'working' || look.status === 'none')
    return <AskCloseLook working={look.status === 'working'} start={start} of="this photo" />;
  const result = look.result;
  if (!result) return null;
  const worry = result.worries.find((w) => w.id === WORRY_OF[questionId]);
  const regions = CLOSE_UPS_FOR.has(questionId) ? result.regions : [];
  if (!worry && regions.length === 0) return null;
  return (
    <section className="flex flex-col gap-2 rounded-[12px] border border-caramel/25 bg-caramel/[0.06] px-3 py-2.5">
      <h3 className="m-0 text-[11px] font-bold uppercase tracking-[0.1em] text-caramel">A close look at this photo</h3>
      {worry && (
        <p className="m-0 text-[14px] leading-snug text-fg">
          <span className="mr-1.5 rounded-full border border-white/15 px-1.5 py-[1px] text-[11px] font-bold text-fg-muted">
            {worry.can_see === 'yes' ? 'can see' : worry.can_see === 'partly' ? 'partly in view' : 'not in this photo'}
          </span>
          {worry.answer}
          {worry.can_see !== 'yes' && worry.needs ? <span className="text-fg-muted"> What would show it: {worry.needs}</span> : null}
        </p>
      )}
      {regions.map((r) => (
        <div key={r.n} className="flex flex-col gap-1.5">
          <RegionCrop url={url} region={r} />
          <p className="m-0 text-[13px] font-semibold text-fg">{r.name}</p>
          <ul className="m-0 flex list-none flex-col gap-1 p-0 text-[13px] leading-snug text-fg-soft">
            {r.findings
              .filter((f) => f.can_see !== 'no')
              .map((f) => (
                <li key={`${r.n}-${f.kind}`}>
                  {f.flag && <b className="mr-1 text-caramel-hi">Check:</b>}
                  {f.kind}
                  {f.where ? <span className="text-fg-subtle"> · {f.where}</span> : null}
                </li>
              ))}
          </ul>
        </div>
      ))}
      <p className="m-0 text-[11.5px] text-fg-subtle">{CLOSE_LOOK_NOTE}</p>
    </section>
  );
}

function QuestionDetail({
  layerId,
  question,
  audience,
  markParts,
  onMark,
  look,
  startLook,
  photoUrl,
}: {
  layerId: string;
  question: PhotoQuestion;
  audience: TowerAudience;
  look: PhotoCloseLook | undefined;
  startLook: ReturnType<typeof useStartPhotoCloseLook>;
  photoUrl: string;
  /** Parts a person can mark on this photo to answer it (bolts on a close-up). */
  markParts: PartLabel[];
  onMark: (part: TowerPart) => void;
}) {
  const answer = useTowerCardAnswer(layerId, question.id, audience);
  return (
    <div className="flex flex-col gap-3.5">
      <div>
        <Pill status={question.status} label={question.status_label} />
      </div>
      <h2 className="m-0 text-[21px] font-bold leading-tight text-balance">{question.question}</h2>
      <section className="flex flex-col gap-1">
        <h3 className="m-0 text-[11px] font-bold uppercase tracking-[0.1em] text-fg-subtle">On this photo</h3>
        <p className="m-0 text-[14.5px] leading-snug text-fg">{question.on_photo}</p>
      </section>
      <CloseLookBlock look={look} start={startLook} questionId={question.id} url={photoUrl} />
      {answer.data && (
        <section className="flex flex-col gap-1">
          <h3 className="m-0 text-[11px] font-bold uppercase tracking-[0.1em] text-fg-subtle">Why it matters</h3>
          <p className="m-0 text-[14.5px] leading-snug text-fg">{answer.data.why}</p>
        </section>
      )}
      {(question.needs || answer.data?.todo) && (
        <section className="flex flex-col gap-1 rounded-[12px] border border-line bg-raised px-3 py-2.5">
          <h3 className="m-0 text-[11px] font-bold uppercase tracking-[0.1em] text-fg-subtle">
            {question.needs ? 'What would answer it' : 'What to do'}
          </h3>
          <p className="m-0 text-[14.5px] leading-snug text-fg">{question.needs ?? answer.data?.todo}</p>
        </section>
      )}
      {answer.data && answer.data.how_sure.because.length > 0 && (
        <section className="flex flex-col gap-1 border-l-2 border-line pl-2.5">
          <h3 className="m-0 text-[11px] font-bold uppercase tracking-[0.1em] text-fg-subtle">How sure · {answer.data.how_sure.label}</h3>
          <ul className="m-0 flex list-none flex-col gap-1 p-0 text-[12.5px] leading-snug text-fg-muted">
            {answer.data.how_sure.because.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </section>
      )}
      {markParts.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {markParts.map(({ id, label }) => (
            <button key={id} type="button" className={SECONDARY} onClick={() => onMark(id)}>
              <Dot part={id} /> Mark a {label.toLowerCase()} on this photo
            </button>
          ))}
        </div>
      )}
      {answer.error && answer.error.status !== 404 && <p className={ALERT}>{answer.error.message}</p>}
    </div>
  );
}

function PhotoWorkspace({
  layerId,
  photo,
  parts,
  scanning,
  audience,
  onAudience,
  onDirtyChange,
  onNextPhoto,
  nextBusy,
  sage,
  photoLabel,
}: {
  layerId: string;
  photo: InspectionPhoto;
  parts: PartLabel[];
  scanning: boolean;
  audience: TowerAudience;
  onAudience: (a: TowerAudience) => void;
  onDirtyChange: (dirty: boolean) => void;
  onNextPhoto: () => void;
  nextBusy: boolean;
  /** The map's Sage chat: a question asked here is answered here (absent where the screen has no chat). */
  sage?: SageLink;
  /** How Sage is told which photo the question is about ("photo 2 of 3, taken … in the "…" inspection"). */
  photoLabel: string;
}) {
  const work = usePhotoWork(layerId, photo.sha256, scanning);
  const othersAsked = useOthersAsked(sage ? towerBase(layerId) : null);
  // The question asked on this photo, and the answer that was Sage's last when it was sent.
  const [asked, setAsked] = useState<{ question: string; since: number | undefined } | null>(null);
  const askSage = (question: string) => {
    if (!sage) return;
    setAsked({ question, since: sage.replyMessageId });
    rememberAsked(towerBase(layerId), question);
    void sage.send(`About ${photoLabel}: ${question}`);
  };
  const questions = usePhotoQuestions(layerId, photo.sha256, audience);
  const look = usePhotoCloseLook(layerId, photo.sha256);
  const startLook = useStartPhotoCloseLook(layerId, photo.sha256);
  const saveMarks = useSaveMarks(layerId, photo.sha256);
  const find = useFindTheRest(layerId, photo.sha256);
  const saveReview = useSaveReview(layerId, photo.sha256);
  const trace = useTrace(layerId, photo.sha256);
  const [draft, dispatch] = useReducer(photoReducer, undefined, emptyPhotoDraft);
  const scanned = parts.filter((p) => p.scanned);
  const marked = parts.filter((p) => !p.scanned);
  const hasQuestions = !!questions.data;
  const [view, setView] = useState<View>({ kind: 'questions' });
  const [step, setStep] = useState<Step | null>(null);
  const [current, setCurrent] = useState<string | null>(null);
  const [useBox, setUseBox] = useState<Record<string, boolean>>({});
  const [selected, setSelected] = useState<string | null>(null);
  const [focus, setFocus] = useState<{ box: Box; nonce: number } | null>(null);
  const [tool, setTool] = useState<'draw' | 'move'>('draw');
  const [addKind, setAddKind] = useState<TowerPart | null>(scanned[0]?.id ?? null);
  const [traced, setTraced] = useState<(Traced & { part: TowerPart }) | null>(null);
  const [drawInstead, setDrawInstead] = useState(false);
  const [addedOutlines, setAddedOutlines] = useState<{ part: TowerPart; box: Box; polygons: number[][][] }[]>([]);
  const [history, setHistory] = useState<{ item: DeckItem; added: Box[] }[]>([]);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [findError, setFindError] = useState<string | null>(null);
  const [remarking, setRemarking] = useState<Partial<Record<TowerPart, boolean>>>({});
  const [skipped, setSkipped] = useState<Set<string>>(() => readSkipped(layerId, photo.sha256));
  const [currentMissed, setCurrentMissed] = useState<string | null>(null);
  const [drawingMissed, setDrawingMissed] = useState(false);

  useEffect(() => {
    if (work.data) dispatch({ type: 'sync', work: work.data });
  }, [work.data]);

  // Without questions (an industry with no cards) the photo opens on the work itself.
  const opened = useRef(false);
  useEffect(() => {
    if (opened.current || questions.isPending) return;
    opened.current = true;
    if (!questions.data) setView(scanned.length ? { kind: 'check' } : marked[0] ? { kind: 'part', part: marked[0].id } : { kind: 'check' });
  }, [questions.isPending, questions.data, scanned.length, marked]);

  const deck = deckOf(work.data, scanned);
  const open = unanswered(deck, draft);
  const foundParts = scanned.filter(({ id }) => jobState(work.data?.parts[id]?.job ?? null).done);
  const allCounted = foundParts.length > 0 && foundParts.every(({ id }) => work.data?.parts[id]?.counted_by_you !== null);
  // Parts the scan could not look at on this photo (no camera angle, another angle than measured, too large, unreadable): a person marks one and finds the rest.
  const notScanned = scanned.filter(({ id }) => {
    const w = work.data?.parts[id];
    return !!w && !w.job && w.marks.length === 0 && !scanning;
  });
  const scanBusy = scanned.some(({ id }) => {
    const w = work.data?.parts[id];
    return (w && jobState(w.job).active) || (scanning && w && !w.job && w.marks.length === 0);
  });
  // The parts a close look counted that the model did not suggest: asked about after the model's own, before "Anything
  // missed?"; a part answered No is not asked again on this device.
  const counted = look.data?.counted?.parts ?? [];
  const missed = missedByModel(counted, work.data, draft, scanned).filter((m) => !skipped.has(m.key));
  const missedItem = missed.find((m) => m.key === currentMissed) ?? missed[0] ?? null;
  const shownStep: Step =
    step ?? (open.length > 0 ? 'check' : missed.length > 0 && !scanBusy ? 'extra' : allCounted && !scanBusy ? 'done' : 'missed');
  const chosen = deck.find((d) => d.key === current) ?? null;
  // One that waits comes first; with every one answered, the chosen one is looked at again.
  const currentItem = chosen && open.length > 0 && !open.includes(chosen) ? open[0] : (chosen ?? open[0] ?? null);

  // --- Each answer is kept as it is given: one save per part at a time, the newest answers sent next. ---
  const versions = useRef<Partial<Record<TowerPart, number>>>({});
  const inFlight = useRef<Partial<Record<TowerPart, boolean>>>({});
  // A refused save is not sent again until the person or the server changed something: it was asked for ever.
  const refused = useRef<Partial<Record<TowerPart, { version: number; work: PartWork }>>>({});
  const timesAway = useRef(0);
  const [tick, setTick] = useState(0);
  const act = useCallback((action: PhotoAction) => {
    if ('part' in action) versions.current[action.part] = (versions.current[action.part] ?? 0) + 1;
    dispatch(action);
  }, []);
  // biome-ignore lint/correctness/useExhaustiveDependencies: tick asks again once a save has ended
  useEffect(() => {
    for (const { id } of scanned) {
      const partWork = work.data?.parts[id];
      const review = draft[id].review;
      if (!partWork || !review.dirty || inFlight.current[id] || !jobState(partWork.job).done) continue;
      const sent = versions.current[id] ?? 0;
      if (refused.current[id]?.version === sent && refused.current[id]?.work === partWork) continue;
      inFlight.current[id] = true;
      saveReview
        .mutateAsync(reviewPayload(id, review, partWork.suggestions))
        .then((saved) => {
          setSaveError(null);
          timesAway.current = 0;
          if ((versions.current[id] ?? 0) === sent) dispatch({ type: 'saved', part: id, work: saved });
        })
        .catch(async (error: Error) => {
          setSaveError(error.message);
          if (serverIsAway(error)) return new Promise<void>((again) => setTimeout(again, askAgainIn(timesAway.current++)));
          refused.current[id] = { version: sent, work: partWork };
          // Somebody else changed this photo's work: the newest is read, and the answers given here stay (syncPart).
          if ('status' in error && error.status === 409) await work.refetch();
        })
        .finally(() => {
          inFlight.current[id] = false;
          setTick((t) => t + 1);
        });
    }
  }, [draft, work.data, tick]);

  const markedDirty = marked.some(({ id }) => draft[id].marksDirty || draft[id].review.dirty);
  const scannedDirty = scanned.some(({ id }) => draft[id].review.dirty);
  useEffect(() => onDirtyChange(markedDirty || scannedDirty), [markedDirty, scannedDirty, onDirtyChange]);

  // A part added with its outline (traced by a tap, or outlined by the close look), shown with it until saved.
  const addOutlined = useCallback(
    (part: TowerPart, box: Box, polygons: number[][][]) => {
      if (polygons.length) setAddedOutlines((o) => [...o, { part, box, polygons }]);
      act({ type: 'review/add', part, box });
    },
    [act],
  );
  const answer = useCallback(
    (kind: 'keep' | 'reject' | 'separate') => {
      const item = currentItem;
      if (!item) return;
      let added: Box[] = [];
      if (kind === 'separate') {
        // The box holds several parts: it becomes the one that fills most of it, the others are added as their own.
        const inBox = countedInside(counted, item.part, item.suggestion.box);
        const own = inBox.reduce((a, b) => (boxArea(b.box) > boxArea(a.box) ? b : a));
        act({ type: 'review/fix', part: item.part, id: item.suggestion.id, box: own.box });
        const others = inBox.filter((c) => c !== own && !draft[item.part].review.added.some((box) => sameBox(box, c.box)));
        for (const c of others) addOutlined(item.part, c.box, c.outline);
        added = others.map((c) => c.box);
      } else act({ type: kind === 'keep' ? 'review/keep' : 'review/reject', part: item.part, id: item.suggestion.id });
      setHistory((h) => [...h, { item, added }]);
      const rest = deck.slice(deck.indexOf(item) + 1);
      // Looking again at what is answered goes through the rest of it; else the next that waits.
      const after = (open.length === 0 ? rest[0] : (rest.find((d) => open.includes(d)) ?? open.find((d) => d.key !== item.key))) ?? null;
      setCurrent(after?.key ?? null);
      setSelected(null);
      if (after) setFocus({ box: after.suggestion.box, nonce: Date.now() });
      else setStep(null);
    },
    [currentItem, act, deck, draft, open, counted, addOutlined],
  );
  const undo = useCallback(() => {
    const last = history[history.length - 1];
    if (!last) return;
    setHistory((h) => h.slice(0, -1));
    const { item, added } = last;
    act({ type: 'review/undo', part: item.part, id: item.suggestion.id, boxes: added });
    setCurrent(item.key);
    setStep('check');
  }, [history, act]);

  // A part the model missed: Yes adds it (its outline, or the box the person draws), No skips it; then the next one.
  const nextMissed = (after: string) => {
    const at = missed.findIndex((m) => m.key === after);
    const next = missed[at + 1] ?? null;
    setCurrentMissed(next?.key ?? null);
    setDrawingMissed(false);
  };
  const skipMissed = (keys: string[]) => {
    const all = new Set([...skipped, ...keys]);
    setSkipped(all);
    keepSkipped(layerId, photo.sha256, all);
  };
  const answerMissed = (kind: 'keep' | 'reject') => {
    if (!missedItem) return;
    const { counted: c, key } = missedItem;
    if (kind === 'reject') skipMissed([key]);
    else if (c.check !== null) {
      setDrawingMissed(true);
      return;
    } else addOutlined(c.part, c.box, c.outline);
    nextMissed(key);
  };
  // The keys below answer through the latest one (it changes with every render).
  const answerMissedRef = useRef(answerMissed);
  answerMissedRef.current = answerMissed;

  const shownMissed = view.kind === 'check' && shownStep === 'extra' ? missedItem : null;
  // biome-ignore lint/correctness/useExhaustiveDependencies: zoom to each part asked about, once
  useEffect(() => {
    if (shownMissed) setFocus({ box: missedBox(shownMissed.counted), nonce: Date.now() });
  }, [shownMissed?.key]);

  // Y keeps, N rejects, U takes back the last answer; Delete removes a box you added.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement || e.metaKey || e.ctrlKey || e.altKey) return;
      const k = e.key.toLowerCase();
      if (view.kind === 'check' && shownStep === 'check' && k === 'y') answer('keep');
      else if (view.kind === 'check' && shownStep === 'check' && k === 'n') answer('reject');
      else if (view.kind === 'check' && shownStep === 'extra' && !drawingMissed && k === 'y') answerMissedRef.current('keep');
      else if (view.kind === 'check' && shownStep === 'extra' && !drawingMissed && k === 'n') answerMissedRef.current('reject');
      else if (view.kind === 'check' && k === 'u') undo();
      else return;
      e.preventDefault();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [view.kind, shownStep, answer, undo, drawingMissed]);

  const finishPhoto = async () => {
    // A part the models found nothing of, or every suggestion answered, is counted once its review is saved.
    for (const { id } of scanned) {
      const partWork = work.data?.parts[id];
      const { review } = draft[id];
      // An answer not kept yet is on its way, unless it was refused: then it is sent once more.
      if (!partWork || (review.dirty && !refused.current[id]) || !maySaveReview(partWork, review)) continue;
      try {
        const saved = await saveReview.mutateAsync(reviewPayload(id, review, partWork.suggestions));
        setSaveError(null);
        dispatch({ type: 'saved', part: id, work: saved });
      } catch (error) {
        setSaveError(error instanceof Error ? error.message : String(error));
        return;
      }
    }
    setStep('done');
  };

  const onTap = (point: Point) => {
    if (!addKind) return;
    setTraced(null);
    trace.mutate({ x: point[0], y: point[1] }, { onSuccess: (t) => setTraced({ ...t, part: addKind }) });
  };
  const keepTraced = () => {
    if (!traced) return;
    addOutlined(traced.part, traced.box, traced.polygons);
    setTraced(null);
  };

  // --- What the photo shows ---
  const question = view.kind === 'question' ? questions.data?.questions.find((q) => q.id === view.id) : undefined;
  const lit =
    view.kind === 'check'
      ? scanned.map((p) => p.id)
      : litParts(question?.lights ?? (view.kind === 'questions' ? 'equipment' : null), parts);
  const boxes: CanvasBox[] = [];
  const partView = view.kind === 'part' ? view.part : null;
  const partWork = partView ? (work.data?.parts[partView] ?? null) : null;
  const partDraft = partView ? draft[partView] : null;
  const partJob = jobState(partWork?.job ?? null);
  const partReviewing = !!partWork && partJob.done && !(partView && remarking[partView]);
  if (partView && partDraft) {
    if (!partReviewing) {
      partDraft.marks.forEach((box, i) =>
        boxes.push({ key: `m:${i}`, box, kind: 'mark', label: String(i + 1), selectable: true, editable: !partJob.active }),
      );
    } else if (partWork) {
      partDraft.marks.forEach((box, i) =>
        boxes.push({ key: `m:${i}`, box, kind: 'mark', label: String(i + 1), selectable: false, editable: false }),
      );
      for (const s of partWork.suggestions) {
        const decision = partDraft.review.decisions[s.id];
        boxes.push({
          key: `s:${s.id}`,
          box: decision?.kind === 'fixed' ? decision.box : s.box,
          kind: decision ? decision.kind : 'suggestion',
          selectable: true,
          editable: decision?.kind !== 'rejected',
        });
      }
      partDraft.review.added.forEach((box, i) => boxes.push({ key: `a:${i}`, box, kind: 'added', selectable: true, editable: true }));
    }
  } else {
    for (const id of lit) {
      const w = work.data?.parts[id];
      if (!w) continue;
      for (const s of w.suggestions) {
        const decision = draft[id].review.decisions[s.id];
        if (view.kind !== 'check' && decision?.kind === 'rejected') continue;
        const key = `${id}:${s.id}`;
        const kind: BoxKind = decision ? decision.kind : 'suggestion';
        boxes.push({
          key,
          box: decision?.kind === 'fixed' ? decision.box : s.box,
          kind,
          color: PART_COLOR[id],
          outline: decision?.kind === 'fixed' || useBox[key] ? undefined : s.outline,
          current: view.kind === 'check' && shownStep === 'check' && currentItem?.key === key,
          lit: decision?.kind !== 'rejected',
          selectable: view.kind === 'check',
          editable: view.kind === 'check' && decision?.kind !== 'rejected',
        });
      }
      draft[id].review.added.forEach((box, i) =>
        boxes.push({
          key: `a:${id}:${i}`,
          box,
          kind: 'added',
          color: PART_COLOR[id],
          outline: addedOutlines.find((o) => o.part === id && sameBox(o.box, box))?.polygons,
          lit: true,
          selectable: view.kind === 'check',
          editable: view.kind === 'check',
        }),
      );
    }
    if (view.kind === 'check' && shownStep === 'extra' && missedItem) {
      const c = missedItem.counted;
      boxes.push({
        key: missedItem.key,
        box: missedBox(c),
        kind: 'suggestion',
        color: PART_COLOR[c.part],
        outline: c.check === null ? c.outline : undefined,
        current: true,
        lit: true,
        selectable: false,
        editable: false,
      });
    }
    if (traced)
      boxes.push({
        key: 'traced',
        box: traced.box,
        kind: 'suggestion',
        color: '#F3EDE6',
        outline: traced.polygons,
        current: true,
        lit: true,
        selectable: false,
        editable: false,
      });
  }

  const onSelect = (key: string | null) => {
    setSelected(key);
    if (view.kind === 'check' && key && !key.startsWith('a:')) {
      const item = deck.find((d) => d.key === key);
      if (item && !draft[item.part].review.decisions[item.suggestion.id]) {
        setCurrent(item.key);
        setStep('check');
      }
    } else if (view.kind !== 'check' && view.kind !== 'part' && key) {
      setView({ kind: 'check' });
    }
  };
  const onDraw = (box: Box) => {
    if (partView) {
      if (partReviewing) act({ type: 'review/add', part: partView, box });
      else if (!partJob.active) act({ type: 'mark/add', part: partView, box });
    } else if (view.kind === 'check' && shownStep === 'extra' && drawingMissed && missedItem) {
      act({ type: 'review/add', part: missedItem.counted.part, box });
      skipMissed([missedItem.key]);
      nextMissed(missedItem.key);
    } else if (view.kind === 'check' && addKind && drawInstead) {
      act({ type: 'review/add', part: addKind, box });
      setDrawInstead(false);
    }
  };
  const onChange = (key: string, box: Box) => {
    if (partView) {
      const [kind, rest] = [key.slice(0, 1), key.slice(2)];
      if (kind === 'm') act({ type: 'mark/fix', part: partView, index: Number(rest), box });
      else if (kind === 's') act({ type: 'review/fix', part: partView, id: rest, box });
      else if (kind === 'a') act({ type: 'review/fix-added', part: partView, index: Number(rest), box });
      return;
    }
    if (key.startsWith('a:')) {
      const [, part, index] = key.split(':');
      act({ type: 'review/fix-added', part: part as TowerPart, index: Number(index), box });
      return;
    }
    const [part, id] = [key.slice(0, key.indexOf(':')) as TowerPart, key.slice(key.indexOf(':') + 1)];
    act({ type: 'review/fix', part, id, box });
  };

  const removeSelected = () => {
    if (!selected) return;
    if (partView) {
      const [kind, rest] = [selected.slice(0, 1), selected.slice(2)];
      if (kind === 'm' && !partReviewing) act({ type: 'mark/delete', part: partView, index: Number(rest) });
      else if (kind === 'a') act({ type: 'review/delete-added', part: partView, index: Number(rest) });
    } else if (selected.startsWith('a:')) {
      const [, part, index] = selected.split(':');
      act({ type: 'review/delete-added', part: part as TowerPart, index: Number(index) });
    }
    setSelected(null);
  };

  let controls: React.ReactNode = null;
  const selectedSuggestion = partView && selected?.startsWith('s:') ? selected.slice(2) : null;
  // Keeping or rejecting a suggestion of a marked part goes on to the next one still to check.
  const decidePart = (id: string, kind: 'keep' | 'reject') => {
    if (!partView || !partWork || !partDraft) return;
    act({ type: kind === 'keep' ? 'review/keep' : 'review/reject', part: partView, id });
    const decision = kind === 'keep' ? ({ kind: 'kept' } as const) : ({ kind: 'rejected' } as const);
    const decided = { ...partDraft.review, decisions: { ...partDraft.review.decisions, [id]: decision } };
    const next = nextUndecided(decided, partWork.suggestions, id);
    setSelected(next ? `s:${next.id}` : null);
    if (next) setFocus({ box: next.box, nonce: Date.now() });
  };
  if (partView && selectedSuggestion && partDraft) {
    const decision = partDraft.review.decisions[selectedSuggestion];
    controls = decision ? (
      <button
        type="button"
        onClick={() => act({ type: 'review/undo', part: partView, id: selectedSuggestion })}
        className={`${SMALL} bg-fg text-panel`}
      >
        <Undo2 className="size-4" /> Undo
      </button>
    ) : (
      <>
        <button type="button" onClick={() => decidePart(selectedSuggestion, 'keep')} className={`${SMALL} bg-caramel text-canvas`}>
          <Check className="size-4" strokeWidth={3} /> Keep
        </button>
        <button type="button" onClick={() => decidePart(selectedSuggestion, 'reject')} className={`${SMALL} bg-bad text-canvas`}>
          <X className="size-4" strokeWidth={3} /> Reject
        </button>
      </>
    );
  } else if (selected && (selected.startsWith('a:') || (partView && selected.startsWith('m:') && !partReviewing))) {
    controls = (
      <button type="button" onClick={removeSelected} className={`${SMALL} bg-fg text-panel`}>
        <Trash2 className="size-4" /> Remove
      </button>
    );
  }

  const canvasTool: CanvasTool = partView
    ? tool
    : view.kind === 'check' && shownStep === 'missed'
      ? drawInstead
        ? 'draw'
        : 'tap'
      : view.kind === 'check' && shownStep === 'extra' && drawingMissed
        ? 'draw'
        : 'move';

  // --- The line on the photo ---
  const suggested = suggestedLine(work.data, scanned);
  let sentence: React.ReactNode = null;
  // On the questions the panel already says what the photo shows; the photo carries a line only while checking.
  if (view.kind === 'check' && shownStep !== 'done' && suggested.some)
    sentence = (
      <>
        The model suggests <b>{suggested.some}</b> here
        {suggested.none.length > 0 && <>, and is not sure of any {suggested.none.join(' or ')}</>}.{' '}
        <span className="text-fg-muted">Nothing is counted until you check.</span>
      </>
    );

  const findTheRest = async () => {
    if (!partView) return;
    setFindError(null);
    setSelected(null);
    try {
      for (const other of unsavedOtherParts(partView, draft)) {
        const savedOther = await saveMarks.mutateAsync(marksPayload(other, draft));
        dispatch({ type: 'saved', part: other, work: savedOther });
      }
      const saved = await saveMarks.mutateAsync(marksPayload(partView, draft));
      dispatch({ type: 'saved', part: partView, work: saved });
      await find.mutateAsync({ part: partView });
      setRemarking((r) => ({ ...r, [partView]: false }));
    } catch (error) {
      setFindError(error instanceof Error ? error.message : String(error));
    }
  };
  const savePartReview = () => {
    if (!partView || !partWork || !partDraft) return;
    saveReview.mutate(reviewPayload(partView, partDraft.review, partWork.suggestions), {
      onSuccess: (saved) => dispatch({ type: 'saved', part: partView, work: saved }),
    });
  };

  const back = (
    <button
      type="button"
      className="inline-flex items-center gap-1.5 self-start bg-transparent p-0 text-[13px] text-fg-muted hover:text-fg cursor-pointer border-0"
      onClick={() => {
        setView({ kind: 'questions' });
        setSelected(null);
        setTraced(null);
      }}
    >
      <ArrowLeft className="size-4" /> All answers
    </button>
  );
  const label = (part: TowerPart) => parts.find((p) => p.id === part) as PartLabel;

  let panel: React.ReactNode;
  if (work.isPending) {
    panel = <p className="m-0 text-[15px] text-fg-soft">Loading this photo…</p>;
  } else if (view.kind === 'questions' && questions.data) {
    panel = (
      <div className="flex flex-col gap-3">
        <ReaderSwitch audience={audience} onChange={onAudience} />
        <ul className="m-0 flex list-none flex-col gap-2 p-0">
          {questions.data.questions.map((q) => (
            <li key={q.id}>
              <button
                type="button"
                onClick={() =>
                  setView(
                    q.id === 'equipment' || (q.lights === 'defects' && scanned.some((p) => litParts('defects', [p]).length))
                      ? { kind: 'check' }
                      : { kind: 'question', id: q.id },
                  )
                }
                className="grid w-full grid-cols-[minmax(0,1fr)_auto] items-center gap-x-2.5 gap-y-1 rounded-[14px] border border-line bg-raised px-3.5 py-3 text-left hover:border-caramel/45 cursor-pointer"
              >
                <span className="text-[14.5px] font-semibold leading-snug text-fg">
                  {q.new && <NewMark />}
                  {q.question}
                </span>
                <Pill status={q.status} label={q.status_label} />
                <span className="col-span-2 text-[12.5px] leading-snug text-fg-muted">{q.on_photo}</span>
              </button>
            </li>
          ))}
        </ul>
        {sage && (
          <div className="flex flex-col gap-2.5 border-t border-white/[0.07] pt-3">
            <span className="text-[13px] font-semibold text-fg-muted">Ask Sage</span>
            {asked && <p className="m-0 text-[14.5px] font-semibold leading-snug text-fg">{asked.question}</p>}
            {asked && <SageAnswerHere sage={sage} since={asked.since} />}
            <AskSageBox othersAsked={othersAsked.data?.questions ?? []} onAsk={askSage} busy={sage.waiting || !!sage.streamingText} />
          </div>
        )}
      </div>
    );
  } else if (view.kind === 'question' && question) {
    panel = (
      <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          {back}
          <ReaderSwitch audience={audience} onChange={onAudience} />
        </div>
        <QuestionDetail
          layerId={layerId}
          question={question}
          audience={audience}
          markParts={question.lights === 'defects' ? marked.filter((p) => litParts('defects', [p]).length) : []}
          onMark={(part) => setView({ kind: 'part', part })}
          look={look.data}
          startLook={startLook}
          photoUrl={photo.url}
        />
      </div>
    );
  } else if (view.kind === 'check') {
    const answered = deck.length - open.length;
    if (deck.length === 0 && foundParts.length === 0 && notScanned.length > 0 && !scanBusy) {
      panel = (
        <div className="flex flex-col gap-3">
          {hasQuestions && back}
          <h2 className="m-0 text-[21px] font-bold leading-tight">This photo was not scanned</h2>
          <p className="m-0 text-[14px] leading-snug text-fg-muted">
            This photo was not scanned for {notScanned.map((p) => p.plural).join(' or ')} (it has no camera angle, was taken from another
            angle than the model knows, is too large, or could not be read). Draw a box around one you see, then let the model find the
            rest.
          </p>
          <div className="flex flex-wrap gap-2">
            {notScanned.map(({ id, label: name }) => (
              <button key={id} type="button" className={SECONDARY} onClick={() => setView({ kind: 'part', part: id })}>
                <Dot part={id} /> Mark a {name.toLowerCase()}
              </button>
            ))}
          </div>
        </div>
      );
    } else if (scanBusy && deck.length === 0) {
      panel = (
        <div className="flex flex-col gap-3">
          {hasQuestions && back}
          <p role="status" className="m-0 flex items-center gap-2 text-[14px] leading-snug text-fg-soft">
            <LoaderCircle className="size-4 shrink-0 animate-spin text-caramel" />
            The models are looking at this photo. Their suggestions show here as soon as they are done.
          </p>
        </div>
      );
    } else if (shownStep === 'check' && currentItem) {
      const item = currentItem;
      const key = item.key;
      panel = (
        <div className="flex flex-col gap-3">
          <div className="flex items-center justify-between gap-2">
            {hasQuestions ? back : <span />}
            {history.length > 0 && (
              <button type="button" className={LINK} onClick={undo}>
                Undo last
              </button>
            )}
          </div>
          <span className={EYEBROW}>
            Check {open.length > 0 ? answered + 1 : deck.indexOf(item) + 1} of {deck.length}
          </span>
          <PartCrop url={photo.url} part={item.part} box={item.suggestion.box} outline={item.suggestion.outline} useBox={!!useBox[key]} />
          <h2 className="m-0 text-[21px] font-bold leading-tight">Is this a {label(item.part).label.toLowerCase()}?</h2>
          <span className="inline-flex items-center gap-2 text-[12.5px] text-fg-muted">
            <span className="inline-block h-1.5 w-16 overflow-hidden rounded-full bg-raised">
              <span className="block h-full bg-caramel" style={{ width: `${Math.round(item.suggestion.score * 100)}%` }} />
            </span>
            {scoreWords(item.suggestion.score)}
          </span>
          {(() => {
            const check = look.data?.result?.checks.find((c) => c.suggestion_id === item.suggestion.id && c.part === item.part);
            if (!check) return null;
            return (
              <p
                className={`m-0 rounded-[10px] border px-2.5 py-2 text-[13px] leading-snug ${
                  check.agrees === 'no' ? 'border-caramel-hi/40 bg-caramel-hi/10 text-caramel-hi' : 'border-white/10 text-fg-soft'
                }`}
              >
                <b>A close look: </b>
                {check.really}
                {check.damage && !/^none/i.test(check.damage) ? ` Damage: ${check.damage}` : ''}
              </p>
            );
          })()}
          {(() => {
            const inBox = countedInside(counted, item.part, item.suggestion.box);
            if (inBox.length < 2) return null;
            return (
              <div className="flex flex-col gap-2 rounded-[10px] border border-caramel/40 bg-caramel/10 px-2.5 py-2">
                <p className="m-0 text-[13px] leading-snug text-fg">
                  <b>
                    A close look sees {inBox.length} {label(item.part).plural.toLowerCase()} in this box.
                  </b>{' '}
                  If they are separate, each is kept with its own outline.
                </p>
                <button type="button" className={`${PRIMARY} self-start`} onClick={() => answer('separate')}>
                  Yes, {inBox.length} separate
                </button>
              </div>
            );
          })()}
          <div className="grid grid-cols-2 gap-2">
            <button
              type="button"
              className={`${BIG} border border-white/15 bg-white/[0.06] text-fg hover:bg-bad/20`}
              onClick={() => answer('reject')}
            >
              No <kbd className="rounded border border-current px-1 font-mono text-[11px] opacity-60">N</kbd>
            </button>
            <button type="button" className={`${BIG} bg-caramel text-canvas hover:bg-caramel-hi`} onClick={() => answer('keep')}>
              Yes <kbd className="rounded border border-current px-1 font-mono text-[11px] opacity-60">Y</kbd>
            </button>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            {item.suggestion.outline?.length ? (
              <button type="button" className={LINK} onClick={() => setUseBox((u) => ({ ...u, [key]: !u[key] }))}>
                {useBox[key] ? 'Show the traced outline' : 'Outline wrong? Show the box'}
              </button>
            ) : (
              <span className="text-[12px] text-fg-subtle">Tap the box on the photo to fix its corners</span>
            )}
            <span className="text-[12px] text-fg-subtle">Each answer is kept as you give it</span>
          </div>
          <div className="flex flex-wrap gap-[5px]" role="group" aria-label="Every suggestion on this photo">
            {deck.map((d, i) => {
              const decision = draft[d.part].review.decisions[d.suggestion.id];
              return (
                <button
                  key={d.key}
                  type="button"
                  aria-label={`${label(d.part).label} ${i + 1}${decision ? (decision.kind === 'rejected' ? ': no' : ': yes') : ''}`}
                  onClick={() => {
                    if (!decision || open.length === 0) {
                      setCurrent(d.key);
                      setFocus({ box: d.suggestion.box, nonce: Date.now() });
                    }
                  }}
                  className={`grid size-[18px] place-items-center rounded-[6px] border-2 p-0 text-[10px] font-extrabold cursor-pointer ${
                    d.key === item.key ? 'outline outline-2 outline-offset-2 outline-fg' : ''
                  } ${decision?.kind === 'rejected' ? 'opacity-35 text-fg-muted' : 'text-canvas'}`}
                  style={{
                    borderColor: PART_COLOR[d.part],
                    background: decision && decision.kind !== 'rejected' ? PART_COLOR[d.part] : 'transparent',
                  }}
                >
                  {decision ? (decision.kind === 'rejected' ? '✕' : '✓') : ''}
                </button>
              );
            })}
          </div>
          {saveError && (
            <p role="alert" className={ALERT}>
              {saveError}
            </p>
          )}
        </div>
      );
    } else if (shownStep === 'extra' && missedItem) {
      const c = missedItem.counted;
      const name = label(c.part).label.toLowerCase();
      panel = (
        <div className="flex flex-col gap-3">
          {hasQuestions && back}
          <span className={EYEBROW}>
            Missed by the model · {missed.indexOf(missedItem) + 1} of {missed.length}
          </span>
          <PartCrop
            url={photo.url}
            part={c.part}
            box={missedBox(c)}
            outline={c.check === null ? c.outline : undefined}
            point={c.check === null ? undefined : c.point}
          />
          <h2 className="m-0 text-[21px] font-bold leading-tight">Is this a {name}?</h2>
          <p className="m-0 text-[14px] leading-snug text-fg-muted">
            {c.check === null
              ? `A close look found and outlined it; the model did not suggest it.`
              : `A close look marked a ${name} here, but its outline was not kept (${c.check}). If it is one, draw its box.`}
          </p>
          {drawingMissed ? (
            <p role="status" className="m-0 rounded-[12px] border border-white/10 bg-raised px-3 py-2 text-[14px] text-fg">
              Drag a box around the {name} on the photo.
            </p>
          ) : (
            <div className="grid grid-cols-2 gap-2">
              <button
                type="button"
                className={`${BIG} border border-white/15 bg-white/[0.06] text-fg hover:bg-bad/20`}
                onClick={() => answerMissed('reject')}
              >
                No <kbd className="rounded border border-current px-1 font-mono text-[11px] opacity-60">N</kbd>
              </button>
              <button type="button" className={`${BIG} bg-caramel text-canvas hover:bg-caramel-hi`} onClick={() => answerMissed('keep')}>
                {c.check === null ? 'Yes' : 'Yes: draw its box'}{' '}
                <kbd className="rounded border border-current px-1 font-mono text-[11px] opacity-60">Y</kbd>
              </button>
            </div>
          )}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <button type="button" className={LINK} onClick={() => skipMissed(missed.map((m) => m.key))}>
              Skip the rest
            </button>
            <span className="text-[12px] text-fg-subtle">Only what you keep is counted</span>
          </div>
          <p className="m-0 text-[11.5px] text-fg-subtle">{CLOSE_LOOK_NOTE}</p>
        </div>
      );
    } else if (shownStep !== 'done') {
      panel = (
        <div className="flex flex-col gap-3">
          {hasQuestions && back}
          <span className={EYEBROW}>Anything missed?</span>
          <h2 className="m-0 text-[21px] font-bold leading-tight">
            {drawInstead ? 'Draw a box around it' : 'Tap a part the model missed'}
          </h2>
          <p className="m-0 text-[14px] leading-snug text-fg-muted">
            {drawInstead
              ? 'Drag a box around the part on the photo.'
              : 'Pick what it is, then tap it on the photo: its outline is traced for you to see before you keep it.'}
          </p>
          <div className="flex flex-wrap gap-1.5" role="group" aria-label="What you are adding">
            {scanned.map(({ id, label: name }) => (
              <button
                key={id}
                type="button"
                aria-pressed={addKind === id}
                onClick={() => {
                  setAddKind(id);
                  setTraced(null);
                }}
                className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-[13px] font-semibold cursor-pointer ${
                  addKind === id ? 'border-fg bg-fg text-canvas' : 'border-white/15 text-fg'
                }`}
              >
                <Dot part={id} /> {name}
              </button>
            ))}
          </div>
          {trace.isPending && (
            <p role="status" className="m-0 flex items-center gap-2 text-[14px] text-fg-soft">
              <LoaderCircle className="size-4 animate-spin text-caramel" /> Tracing…
            </p>
          )}
          {trace.error && (
            <p role="alert" className={ALERT}>
              {trace.error.message}
            </p>
          )}
          {traced && (
            <div className="flex flex-col gap-2 rounded-[12px] border border-white/10 bg-raised p-3">
              <p className="m-0 text-[14px] text-fg">Is the white outline the {label(traced.part).label.toLowerCase()}?</p>
              <div className="flex flex-wrap gap-2">
                <button type="button" className={PRIMARY} onClick={keepTraced}>
                  <Check className="size-4" /> Keep it
                </button>
                <button
                  type="button"
                  className={SECONDARY}
                  onClick={() => {
                    setTraced(null);
                    setDrawInstead(true);
                  }}
                >
                  Wrong shape: draw a box
                </button>
              </div>
            </div>
          )}
          {!drawInstead && !traced && (
            <button type="button" className={LINK} onClick={() => setDrawInstead(true)}>
              Draw a box instead
            </button>
          )}
          {look.data?.counting ? (
            <p role="status" className="m-0 flex items-center gap-2 text-[13px] text-fg-muted">
              <LoaderCircle className="size-4 animate-spin text-caramel" /> A close look is counting the parts on this photo…
            </p>
          ) : countedWords(counted, scanned) ? (
            <p className="m-0 text-[12.5px] leading-snug text-fg-subtle">
              A close look: {countedWords(counted, scanned)}. Suggestions only: the count is what you kept.
            </p>
          ) : null}
          {scanned.some(({ id }) => draft[id].review.added.length > 0) && (
            <p className="m-0 text-[13px] text-fg-muted">
              Added by you:{' '}
              {scanned
                .filter(({ id }) => draft[id].review.added.length > 0)
                .map(({ id, label: name }) => `${draft[id].review.added.length} ${name.toLowerCase()}`)
                .join(', ')}
              . Tap one on the photo to remove it.
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            <button type="button" className={PRIMARY} disabled={saveReview.isPending} onClick={finishPhoto}>
              {saveReview.isPending ? <LoaderCircle className="size-4 animate-spin" /> : <Check className="size-4" />}
              {scanned.some(({ id }) => draft[id].review.added.length > 0) ? 'Done with this photo' : 'Nothing missed: done'}
            </button>
            {deck.length > 0 && (
              <button
                type="button"
                className={SECONDARY}
                onClick={() => {
                  setStep('check');
                  setCurrent(deck[0]?.key ?? null);
                }}
              >
                Back to the checks
              </button>
            )}
          </div>
          {saveError && (
            <p role="alert" className={ALERT}>
              {saveError}
            </p>
          )}
        </div>
      );
    } else {
      panel = (
        <div className="flex flex-col gap-3">
          {hasQuestions && back}
          <span className={EYEBROW}>This photo is checked</span>
          <h2 className="m-0 text-[21px] font-bold leading-tight">Counted by you on this photo</h2>
          <div className="flex flex-col gap-2">
            {scanned.map(({ id, plural }) => {
              const w = work.data?.parts[id];
              return (
                <div key={id} className="flex items-center justify-between rounded-[12px] bg-raised px-3 py-2.5 text-[15px]">
                  <span className="inline-flex items-center gap-2 capitalize">
                    <Dot part={id} /> {plural}
                  </span>
                  <b className="tabular-nums text-[18px]">{w?.counted_by_you ?? '–'}</b>
                </div>
              );
            })}
          </div>
          {look.data?.counting ? (
            <p role="status" className="m-0 flex items-center gap-2 text-[13px] text-fg-muted">
              <LoaderCircle className="size-4 animate-spin text-caramel" /> A close look is counting the parts on this photo…
            </p>
          ) : countedWords(counted, scanned) ? (
            <p className="m-0 text-[12.5px] leading-snug text-fg-subtle">
              A close look: {countedWords(counted, scanned)}. Suggestions only: the count is what you kept.
            </p>
          ) : null}
          <p className="m-0 text-[12.5px] leading-snug text-fg-subtle">
            Photos overlap, so the tower's count is the most seen on one photo, not a sum. Comparing with the tenant list (what each
            contract allows) is coming.
          </p>
          <div className="flex flex-wrap gap-2">
            <button type="button" className={PRIMARY} disabled={nextBusy} onClick={onNextPhoto}>
              {nextBusy && <LoaderCircle className="size-4 animate-spin" />}
              Go to the next photo
            </button>
            <button
              type="button"
              className={SECONDARY}
              onClick={() => {
                setStep('check');
                setCurrent(deck[0]?.key ?? null);
              }}
            >
              Look again
            </button>
          </div>
        </div>
      );
    }
  } else if (partView && partWork && partDraft) {
    const partLabel = label(partView);
    const marksNeeded = partLabel.scanned ? 1 : MARKS_TO_FIND;
    panel = (
      <div className="flex flex-col gap-3">
        {hasQuestions && back}
        {marked.length > 1 && (
          <div className="flex flex-wrap gap-1.5" role="radiogroup" aria-label="Part to mark">
            {marked.map(({ id, label: name }) => (
              <button
                key={id}
                type="button"
                role="radio"
                aria-checked={partView === id}
                onClick={() => setView({ kind: 'part', part: id })}
                className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-[13px] font-semibold cursor-pointer ${
                  partView === id ? 'border-fg bg-fg text-canvas' : 'border-white/15 text-fg'
                }`}
              >
                {name}
              </button>
            ))}
          </div>
        )}
        {!partReviewing ? (
          <>
            <h2 className="m-0 text-[21px] font-bold leading-tight">Mark {partLabel.plural}</h2>
            <p className="m-0 text-[14px] leading-snug text-fg-muted">
              Draw a box around at least {marksNeeded} {marksNeeded === 1 ? partLabel.label.toLowerCase() : partLabel.plural}, then let the
              finder suggest the rest.
            </p>
            <span className="text-[13px] tabular-nums text-fg-muted">
              {partDraft.marks.length} marked
              {partDraft.marks.length < marksNeeded && ` · ${marksNeeded - partDraft.marks.length} more to find the rest`}
            </span>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                className={PRIMARY}
                disabled={partDraft.marks.length < marksNeeded || partJob.active || saveMarks.isPending || find.isPending}
                onClick={findTheRest}
              >
                {saveMarks.isPending || find.isPending ? (
                  <LoaderCircle className="size-4 animate-spin" />
                ) : (
                  <ScanSearch className="size-4" />
                )}
                Find the rest
              </button>
              {partJob.done && remarking[partView] && (
                <button type="button" className={SECONDARY} onClick={() => setRemarking((r) => ({ ...r, [partView]: false }))}>
                  Back to the review
                </button>
              )}
            </div>
            {partJob.line && (
              <p role={partJob.failed ? 'alert' : 'status'} className={`m-0 text-[14px] ${partJob.failed ? 'text-bad' : 'text-fg-soft'}`}>
                {partJob.line}
              </p>
            )}
            {findError && (
              <p role="alert" className={ALERT}>
                {findError}
              </p>
            )}
          </>
        ) : (
          <>
            <p role="status" className="m-0 text-[17px] font-bold tabular-nums text-fg">
              {countLine(partWork, partDraft.review)}
            </p>
            <p className="m-0 text-[14px] leading-snug text-fg-muted">
              {partWork.suggestions.length > 0
                ? `Tap a box to keep or reject it, drag its corners to fix it, and draw a box around any ${partLabel.label.toLowerCase()} the finder missed. Nothing is counted until you save.`
                : `The finder found no more ${partLabel.plural}. Draw a box around any it missed, then save: nothing is counted until you save.`}
            </p>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                className={PRIMARY}
                disabled={!maySaveReview(partWork, partDraft.review) || saveReview.isPending}
                onClick={savePartReview}
              >
                {saveReview.isPending ? <LoaderCircle className="size-4 animate-spin" /> : <Check className="size-4" />}
                Save review
              </button>
              {undecided(partDraft.review, partWork.suggestions).length > 0 && (
                <button
                  type="button"
                  className={SECONDARY}
                  onClick={() => {
                    const next = nextUndecided(partDraft.review, partWork.suggestions, selectedSuggestion);
                    setSelected(next ? `s:${next.id}` : null);
                    if (next) setFocus({ box: next.box, nonce: Date.now() });
                  }}
                >
                  Next to check
                </button>
              )}
              <button
                type="button"
                className={SECONDARY}
                onClick={() => {
                  setRemarking((r) => ({ ...r, [partView]: true }));
                  setSelected(null);
                }}
              >
                Change marks
              </button>
            </div>
            {saveReview.error && (
              <p role="alert" className={ALERT}>
                {saveReview.error.message}
              </p>
            )}
          </>
        )}
      </div>
    );
  } else {
    panel = work.error ? (
      <p role="alert" className={ALERT}>
        {work.error.message}
      </p>
    ) : null;
  }

  return (
    <div className="flex flex-1 min-h-0 flex-col lg:flex-row">
      <div className="relative min-h-[48vh] flex-1">
        <PhotoCanvas
          url={photo.url}
          width={photo.width}
          height={photo.height}
          alt={`Tower photo ${photo.sha256.slice(0, 8)}`}
          boxes={boxes}
          selected={selected}
          tool={canvasTool}
          disabled={!work.data}
          focus={focus}
          onSelect={onSelect}
          onDraw={onDraw}
          onChange={onChange}
          onTap={onTap}
          onToolChange={partView ? setTool : undefined}
          spotlight={!partView && lit.length > 0 && boxes.length > 0}
          selectedControls={controls}
        />
        {sentence && (
          <p
            role="status"
            className="pointer-events-none absolute left-3 top-3 m-0 max-w-[min(64ch,calc(100%-24px))] rounded-[14px] border border-white/10 bg-panel/80 px-3.5 py-2.5 text-[14px] leading-snug text-fg backdrop-blur-md"
          >
            {sentence}
          </p>
        )}
      </div>
      <aside className="flex shrink-0 flex-col gap-4 overflow-y-auto border-t border-white/10 p-4 lg:w-[390px] lg:border-t-0 lg:border-l max-lg:max-h-[52vh]">
        {questions.error && questions.error.status !== 404 && <p className={ALERT}>{questions.error.message}</p>}
        {panel}
        {partView && (
          <div className="flex flex-wrap gap-x-3 gap-y-1.5 text-[12px] text-fg-soft">
            {(partReviewing ? (['mark', 'suggestion', 'kept', 'added', 'rejected'] as BoxKind[]) : (['mark'] as BoxKind[])).map((kind) => (
              <span key={kind} className="inline-flex items-center gap-1.5">
                <span
                  className="inline-block h-3 w-4 rounded-[3px]"
                  style={{ border: `2px ${BOX_STYLE[kind].dash ? 'dashed' : 'solid'} ${BOX_STYLE[kind].stroke}` }}
                />
                {
                  {
                    mark: 'Your marks',
                    suggestion: 'To check',
                    kept: 'Kept',
                    added: 'Added by you',
                    rejected: 'Rejected',
                    fixed: 'Fixed',
                    lookalike: 'Other parts',
                  }[kind]
                }
              </span>
            ))}
          </div>
        )}
      </aside>
    </div>
  );
}

/** The photo screen over the whole window, for one photo at a time of an inspection. */
export function PhotoMarking({
  layerId,
  layerName,
  photos,
  parts = TOWER_PARTS,
  scanning = false,
  startIndex,
  note,
  onClose,
  sage,
}: {
  layerId: string;
  layerName: string;
  photos: InspectionPhoto[];
  /** The parts this inspection marks (the server's list); the tower parts when it gives none. */
  parts?: PartLabel[];
  /** The trained models are scanning the inspection's photos now. */
  scanning?: boolean;
  startIndex: number;
  /** A line shown when the screen opens (the server's words when no photo is left to check). */
  note?: string | null;
  onClose: () => void;
  /** The map's Sage chat, to ask Sage about a photo here. */
  sage?: SageLink;
}) {
  const queryClient = useQueryClient();
  const [index, setIndex] = useState(startIndex);
  const [dirty, setDirty] = useState(false);
  const [searching, setSearching] = useState(false);
  const [message, setMessage] = useState<string | null>(note ?? null);
  const { audience, setAudience } = useTowerRole();
  const photo = photos[index];

  const mayLeave = () => !dirty || window.confirm('Leave this photo? Your unsaved marks or checks on it will be lost.');
  const go = (next: number) => {
    if (next === index || !mayLeave()) return;
    setIndex(next);
    setDirty(false);
    setMessage(null);
  };
  const close = () => {
    if (mayLeave()) onClose();
  };
  const nextToCheck = async () => {
    setSearching(true);
    setMessage(null);
    try {
      const next = photoToOpen(await photosToCheckNow(queryClient, layerId), photos, photo?.sha256 ?? null);
      if (next.index === null) setMessage(next.note);
      else go(next.index);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : String(error));
    } finally {
      setSearching(false);
    }
  };
  const taken = photo ? takenLine(photo) : null;

  return (
    <DialogPrimitive.Root open onOpenChange={(open) => !open && close()}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Content
          aria-describedby={undefined}
          className="fixed inset-0 z-[60] flex flex-col bg-canvas text-fg outline-none"
          style={{ fontFamily: PANEL_FONT }}
          onPointerDownOutside={(e) => e.preventDefault()}
        >
          <header className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-white/10 px-3 py-2.5 sm:px-4">
            <button
              type="button"
              aria-label="Close the photo screen"
              onClick={close}
              className="flex size-11 items-center justify-center rounded-full text-fg-muted hover:bg-white/10 hover:text-fg cursor-pointer pointer-fine:size-10"
            >
              <X className="size-5" />
            </button>
            <div className="flex min-w-0 flex-1 flex-col">
              <DialogPrimitive.Title className="m-0 truncate text-[17px] font-bold">{layerName}</DialogPrimitive.Title>
              <span className="truncate text-[13px] text-fg-muted tabular-nums">
                Photo {index + 1} of {photos.length}
                {taken && ` · ${taken}`}
              </span>
            </div>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                aria-label="Previous photo"
                disabled={index === 0}
                onClick={() => go(index - 1)}
                className="flex size-11 items-center justify-center rounded-full bg-white/[0.06] hover:bg-white/[0.12] disabled:opacity-40 cursor-pointer disabled:cursor-default pointer-fine:size-10"
              >
                <ChevronLeft className="size-5" />
              </button>
              <button
                type="button"
                aria-label="Next photo"
                disabled={index >= photos.length - 1}
                onClick={() => go(index + 1)}
                className="flex size-11 items-center justify-center rounded-full bg-white/[0.06] hover:bg-white/[0.12] disabled:opacity-40 cursor-pointer disabled:cursor-default pointer-fine:size-10"
              >
                <ChevronRight className="size-5" />
              </button>
              <button type="button" className={SECONDARY} disabled={searching} onClick={nextToCheck}>
                {searching && <LoaderCircle className="size-4 animate-spin" />}
                Next photo to check
              </button>
            </div>
            {message && (
              <p role="status" className="m-0 w-full text-[13px] text-caramel-hi">
                {message}
              </p>
            )}
          </header>
          {photo ? (
            <PhotoWorkspace
              key={photo.sha256}
              layerId={layerId}
              photo={photo}
              parts={parts}
              scanning={scanning}
              audience={audience}
              onAudience={setAudience}
              onDirtyChange={setDirty}
              onNextPhoto={nextToCheck}
              nextBusy={searching}
              sage={sage}
              photoLabel={`photo ${index + 1} of ${photos.length}${taken ? ` (${taken.replace(/^Taken/, 'taken')})` : ''} in the "${layerName}" inspection`}
            />
          ) : (
            <p className="m-0 p-6 text-[15px] text-fg-soft">This inspection has no photos.</p>
          )}
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}
