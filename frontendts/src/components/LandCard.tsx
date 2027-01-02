import { ChevronLeft } from 'lucide-react';
import { type ReactNode, useEffect, useRef, useState } from 'react';
import { FieldYear } from '@/components/FieldYear';
import { isLandKey, LandGlyph } from '@/components/LandScene';
import { ParcelNumber } from '@/components/ParcelNumber';
import { Trouble } from '@/components/Trouble';
import { useCardFocus } from '@/hooks/useCardFocus';
import type { LandFacts } from '@/hooks/useFieldTaps';
import type { FieldThrough } from '@/hooks/useFieldYear';
import { useLandRows } from '@/hooks/useLandMaps';
import type { FieldParcels } from '@/hooks/useParcels';
import { PLAIN, STRONG } from '@/lib/landButtons';
import type { ServerError } from '@/lib/serverError';
import { type CropOption, CropPicker } from './CropPicker';
import { useInDrawer } from './MapDrawer';

// One card for a piece of land, whoever drew it: a field the reader outlined or a plot Ingabe found. The same facts in
// the same places, and the same things a person who stands on it can put right: what grows there, its line, its name,
// or that it is no field (Roger, 2026-12-22). Until then only the reader's own fields had a card.

export interface LandFact {
  label: string;
  value?: string | null;
  note?: string | null;
  /** The map of the land it is this land's own figure of, and how far along its strip that lies: drawn beside it. */
  drawn?: { kind: string; at: number };
  /** The registered parcels it lies on: their numbers take the place of `value`. */
  parcels?: FieldParcels['parcels'];
}

/** What it is, in one line under its name: "Beans, 520 m²". */
export function landAbout(facts: LandFacts | undefined, size: string): string {
  const crops = facts?.crops_said;
  return crops ? `${crops[0].toUpperCase()}${crops.slice(1)}, ${size}` : size;
}

/** What is known of a piece of land, each thing on a line of its own; what is not known has none, or says why. */
export function landFacts(
  facts: LandFacts | undefined,
  more: {
    /** The photo is sharp enough that its plants are counted without anyone asking; `counting` while that goes on. */
    countedByItself?: boolean;
    counting?: boolean;
    cover?: { share: number | null; why_not: string | null };
    through?: FieldThrough;
    /** The registered parcels it lies on. */
    parcels?: FieldParcels;
  },
): LandFact[] {
  const drawn = (kind: string) => (facts?.drawn?.[kind] === undefined ? undefined : { kind, at: facts.drawn[kind] });
  return [
    // what the land is called in the register comes first: the rest is what is known of it
    { label: 'Parcel', value: more.parcels?.said, note: more.parcels?.note, parcels: more.parcels?.parcels },
    {
      label: 'Plants',
      // "about 700 plants" and "plants too small to count yet" stand beside the word Plants here
      value: facts?.plants_said?.replace(/^plants | plants$/, '') ?? (more.counting ? 'being counted…' : null),
      note: facts?.plants_note ?? (more.countedByItself && facts?.plants_said && !facts.no_number ? 'Counted from the photo' : null),
    },
    {
      label: 'Green cover',
      value: typeof more.cover?.share === 'number' ? `${Math.round(more.cover.share * 100)}%` : null,
      note: more.cover?.why_not,
    },
    { label: 'Health', value: facts?.health_said, note: facts?.health_note },
    { label: 'Warmth', value: facts?.temperature_said, note: facts?.temperature_note },
    { label: 'Satellite', value: facts?.satellite_said, note: facts?.satellite_note, drawn: drawn('satellite_plants') },
    { label: 'Growth', value: more.through?.growth_said, note: more.through?.growth_note, drawn: drawn('satellite_growth') },
    { label: 'Soil moisture', value: facts?.soil_said, note: facts?.soil_note, drawn: drawn('satellite_soil_moisture') },
    { label: 'Slope', value: more.through?.slope_said, note: more.through?.slope_note, drawn: drawn('land_slope') },
  ].filter((fact) => fact.value || fact.note);
}

export function LandCard({
  photo,
  name,
  called,
  about,
  aboutNote,
  known,
  through,
  crops,
  ownName,
  nameNote,
  off,
  back = 'All fields',
  onBack,
  onCrops,
  onMoveLine,
  onName,
  onTakeOff,
  onAsk,
  children,
}: {
  /** The drone photo it lies on: its land's maps say in which colours its readings are drawn. */
  photo: string | null | undefined;
  /** "Nursery · field 7": the farm's own name for it and the number it always keeps. */
  name: string;
  /** What it is without that name: "Field 7", "Plot 12". */
  called: string;
  /** What grows there and how large it is, under the name, and a note on that. */
  about: string;
  aboutNote?: string | null;
  known: LandFact[];
  /** Its year from the satellite, once that is kept. */
  through?: FieldThrough;
  /** What can be said to grow there; null where nothing can. */
  crops: { options: CropOption[]; most: number; named: string[] } | null;
  ownName: string | null;
  /** What a name does, under the box it is typed in. */
  nameNote: string;
  /** Taking it off: its button and, where that cannot be undone, what is asked first and the button that does it. */
  off: { button: string; sure?: { ask: string; yes: string } };
  /** What the way back to the list is called. */
  back?: string;
  onBack?: () => void;
  // Each resolves once the server has it, and rejects with the server's reason; without one the card has no such button.
  onCrops?: (crops: string[]) => Promise<unknown>;
  onMoveLine?: () => void;
  onName?: (name: string) => Promise<unknown>;
  onTakeOff?: () => Promise<unknown>;
  /** Sends a question about this land to Sage. */
  onAsk?: (question: string) => void;
  /** What only some land has: its flights, its documents. */
  children?: ReactNode;
}) {
  const inDrawer = useInDrawer();
  const maps = useLandRows(photo);
  const [step, setStep] = useState<'crops' | 'name' | 'off' | null>(null);
  // A step takes the place of the buttons: whoever works with keys, or hears the page, is taken into it, and back to its
  // button when it closes.
  const card = useRef<HTMLDivElement>(null);
  const was = useRef(step);
  useEffect(() => {
    const goTo = step ? `[data-step="${step}"]` : was.current && `[data-opens="${was.current}"]`;
    was.current = step;
    if (goTo) card.current?.querySelector<HTMLElement>(goTo)?.focus();
  }, [step]);
  const heading = useCardFocus('land', called); // and so with the card itself
  const [typed, setTyped] = useState('');
  const [question, setQuestion] = useState('');
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const go = (next: typeof step) => {
    setStep(next);
    setProblem(null);
  };
  const save = (work: Promise<unknown>) => {
    setSaving(true);
    work
      .then(
        () => go(null),
        (error: ServerError) => setProblem(error.message),
      )
      .finally(() => setSaving(false));
  };
  const cropsNamed = !!crops?.named.length;
  return (
    <div ref={card} className="flex flex-col gap-3">
      {onBack && (
        <button
          type="button"
          onClick={onBack}
          className="-mb-2 -ml-1 inline-flex min-h-11 cursor-pointer items-center gap-1 self-start rounded-full pr-3 text-[14px] font-semibold text-caramel hover:bg-white/5 pointer-fine:min-h-9"
        >
          <ChevronLeft className="size-5" aria-hidden="true" /> {back}
        </button>
      )}
      <div>
        <h3 ref={heading} tabIndex={-1} className="m-0 text-[20px] leading-snug font-semibold">
          {name}
        </h3>
        <p className="m-0 text-[14px] leading-snug text-fg-soft">{about}</p>
        {aboutNote && <p className="m-0 text-[12px] leading-snug text-fg-muted">{aboutNote}</p>}
      </div>
      <dl className="m-0 grid grid-cols-[auto_1fr] gap-x-6 gap-y-2.5 text-[14px] leading-snug empty:hidden">
        {known.map(({ label, value, note, drawn, parcels }) => {
          const map = drawn && maps?.find((row) => row.kind === drawn.kind);
          return (
            <div key={label} className="contents">
              <dt className="text-fg-muted">{label}</dt>
              <dd className="m-0 flex items-start justify-between gap-3">
                <span className="min-w-0">
                  {parcels?.length === 1 ? <ParcelNumber {...parcels[0]} /> : value && <span className="font-semibold">{value}</span>}
                  {parcels && parcels.length > 1 && (
                    <ul className="m-0 mt-1 flex list-none flex-col gap-1.5 p-0">
                      {parcels.map((one) => (
                        <li key={one.upi}>
                          <ParcelNumber {...one} />
                          <span className="block text-[12px] text-fg-muted">
                            {[one.part, one.size && `parcel of ${one.size}`].filter(Boolean).join(', ')}
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                  {note && <span className="block text-[12px] text-fg-muted">{note}</span>}
                </span>
                {value && drawn && map && isLandKey(map.key) && (
                  <LandGlyph of={map.key} colours={map.colours} at={drawn.at} className="-my-0.5 size-9" />
                )}
              </dd>
            </div>
          );
        })}
      </dl>
      {through?.year && <FieldYear year={through.year} />}
      {step === null && (
        <div className="flex flex-wrap gap-2">
          {onCrops && !!crops?.options.length && (
            <button type="button" data-opens="crops" className={PLAIN} onClick={() => go('crops')}>
              {cropsNamed ? 'Change the crops' : 'What grows here?'}
            </button>
          )}
          {onMoveLine && (
            <button type="button" className={PLAIN} onClick={onMoveLine}>
              Move its line
            </button>
          )}
          {onName && (
            <button
              type="button"
              data-opens="name"
              className={PLAIN}
              onClick={() => {
                setTyped(ownName ?? '');
                go('name');
              }}
            >
              {ownName ? 'Rename it' : 'Name it'}
            </button>
          )}
          {onTakeOff && (
            <button
              type="button"
              data-opens="off"
              className={PLAIN}
              disabled={saving}
              onClick={() => (off.sure ? go('off') : save(onTakeOff()))}
            >
              {off.button}
            </button>
          )}
        </div>
      )}
      {step === 'crops' && crops && onCrops && (
        <div className="flex flex-col gap-2">
          <p data-step="crops" tabIndex={-1} className="m-0 text-[13px] outline-none">
            What grows here? Where crops grow mixed, tap the main one first.
          </p>
          <CropPicker
            where={called}
            options={crops.options}
            most={crops.most}
            named={crops.named}
            saving={saving}
            onCancel={() => go(null)}
            onSave={(chosen) => save(onCrops(chosen))}
          />
        </div>
      )}
      {step === 'name' && onName && (
        <form
          className="flex flex-wrap items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (!saving) save(onName(typed));
          }}
        >
          <input
            data-step="name"
            className="min-h-11 flex-1 rounded-[12px] border border-white/10 bg-raised px-3 text-[13px] text-fg pointer-fine:min-h-9"
            placeholder="Your own name for it, e.g. Block A"
            aria-label={`Your own name for ${called}`}
            maxLength={40}
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
          />
          <button type="submit" className={STRONG} disabled={saving}>
            Save
          </button>
          <button type="button" className={PLAIN} onClick={() => go(null)}>
            Cancel
          </button>
          <span className="basis-full text-[12px] text-fg-muted">{nameNote}</span>
        </form>
      )}
      {step === 'off' && onTakeOff && off.sure && (
        <div className="flex flex-wrap items-center gap-2">
          <span data-step="off" tabIndex={-1} className="basis-full text-[13px] outline-none">
            {off.sure.ask}
          </span>
          <button type="button" className={PLAIN} disabled={saving} onClick={() => save(onTakeOff())}>
            {off.sure.yes}
          </button>
          <button type="button" className={STRONG} onClick={() => go(null)}>
            Keep
          </button>
        </div>
      )}
      {problem && <Trouble>{problem}</Trouble>}
      {step !== 'off' && children}
      {onAsk && (
        // on a wide screen the map's own question box asks about the picked land; on a phone the drawer covers it
        <form
          className={`flex gap-2 ${inDrawer ? 'lg:hidden' : ''}`}
          onSubmit={(e) => {
            e.preventDefault();
            const asked = question.trim();
            if (!asked) return;
            onAsk(asked);
            setQuestion('');
          }}
        >
          <input
            className="min-h-11 flex-1 rounded-[12px] border border-white/10 bg-raised px-3 text-[13px] text-fg pointer-fine:min-h-9"
            placeholder={`Ask Sage about ${called}…`}
            aria-label={`Ask Sage about ${called}`}
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
          />
          <button type="submit" className={STRONG} disabled={!question.trim()}>
            Ask
          </button>
        </form>
      )}
    </div>
  );
}
