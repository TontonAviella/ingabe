import { ChevronDown } from 'lucide-react';
import { useEffect, useRef } from 'react';
import { AskCloseLook } from '@/components/AskCloseLook';
import { AnswerSaid } from '@/components/CardAnswer';
import { useStartFarmCloseLook } from '@/hooks/useCloseLook';
import type { CloseLook, SeenPlace } from '@/hooks/useDroneCards';
import type { useSeenPlaces } from '@/hooks/useSeenPlaces';

// What someone should check on the ground: the one answer about a farm photo that an AI model gives, when a person asks for
// it. Until 2026-12-22 the things to check were shown nowhere, and the places it saw were numbered circles on the map.

/** Before there is an answer: how it stands, told to a screen reader when it changes, with the button that asks for one. */
export function AskForCloseLook({ layerId, look, what }: { layerId: string; look: CloseLook; what: string }) {
  const start = useStartFarmCloseLook(layerId, look.href);
  return (
    <div className="flex flex-col gap-4">
      <div role="status">
        <AnswerSaid what={what} />
      </div>
      {(look.state === 'none' || look.state === 'failed') && <AskCloseLook working={false} start={start} of="this photo" />}
    </div>
  );
}

/** One place it saw up close: a tap goes there on the land and opens what was seen, which speaks of the picture ("the plot at
 * the top left"). */
function Place({ place, open, onToggle }: { place: SeenPlace; open: boolean; onToggle: () => void }) {
  const row = useRef<HTMLLIElement>(null);
  useEffect(() => {
    if (open) row.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }, [open]);
  const [first] = place.said;
  return (
    <li ref={row} className="flex flex-col border-b border-line last:border-b-0">
      <button
        type="button"
        aria-expanded={open}
        onClick={onToggle}
        className="flex min-h-11 w-full cursor-pointer items-center gap-3 rounded-[10px] py-2 pr-1 text-left hover:bg-white/[0.04]"
      >
        {!open && <img src={place.picture} alt="" loading="lazy" className="size-14 shrink-0 rounded-[10px] bg-raised object-cover" />}
        <span className="flex min-w-0 flex-1 flex-col">
          <span className="text-[15px] font-semibold text-fg">{place.name}</span>
          {!open && first && (
            <span className="line-clamp-2 text-[13px] leading-snug text-fg-muted">
              {first.label}: {first.text}
            </span>
          )}
        </span>
        <ChevronDown className={`size-4 shrink-0 text-fg-muted transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden="true" />
      </button>
      {open && (
        <div className="flex flex-col gap-2.5 pb-3">
          <img
            src={place.picture}
            alt={`${place.name} from above`}
            className="aspect-square w-full rounded-[12px] bg-raised object-contain"
          />
          {place.said.map(({ label, text }) => (
            <p key={`${label} ${text}`} className="m-0 text-[14px] leading-snug text-fg-soft">
              <b className="font-semibold text-fg">{label}: </b>
              {text}
            </p>
          ))}
        </div>
      )}
    </li>
  );
}

/** The things to check, then the places it saw up close, which are marked on the land with the same letters. */
export function SeenUpClose({ look, seen }: { look: CloseLook; seen: ReturnType<typeof useSeenPlaces> }) {
  return (
    <>
      {look.checks.length > 0 && (
        <ul className="m-0 flex list-none flex-col border-t border-line p-0">
          {look.checks.map((check) => (
            <li key={check} className="border-b border-line py-2.5 text-[14px] leading-snug text-fg-soft last:border-b-0">
              {check}
            </li>
          ))}
        </ul>
      )}
      {look.places.length > 0 && (
        <div className="flex flex-col">
          <span className="pb-1 text-[14px] font-semibold text-fg">Seen up close</span>
          <ul className="m-0 flex list-none flex-col p-0">
            {look.places.map((place) => (
              <Place key={place.mark} place={place} open={place.mark === seen.opened} onToggle={() => seen.toggle(place)} />
            ))}
          </ul>
        </div>
      )}
    </>
  );
}
