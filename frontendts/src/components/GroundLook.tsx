import { AskCloseLook } from '@/components/AskCloseLook';
import { useGroundCloseLook, useStartGroundCloseLook } from '@/hooks/useCloseLook';
import type { GroundCloseLook } from '@/lib/towerContract';

// Claude's close look at a photo taken on the ground (a phone photo of a farm), under the photo. A person asks for
// it, for this one photo (it goes to Claude); then it shows the plants Claude names, what it thinks is wrong with them and
// the signs it saw, for a person to check. How often that was right stands under it (docs/evidence/ground_look_cause_2026_12_22).
// Where the look is not offered (switched off, a drone photo, a Telecom project) the server answers 404: nothing shows.

const SAID: Partial<Record<GroundCloseLook['state'], string>> = {
  failed: 'The close look did not work this time.',
  spent: 'Ingabe has taken all the close looks it can for today. Ask again tomorrow.',
};

export function GroundLook({ layerId, sha256 }: { layerId: string; sha256: string }) {
  const look = useGroundCloseLook(layerId, sha256);
  const start = useStartGroundCloseLook(layerId, sha256);
  if (!look.data) return null;
  const { state, note } = look.data;
  if (!note) {
    return (
      <>
        {SAID[state] && !start.isPending && (
          <p role="status" className="m-0 text-[13px] leading-snug text-fg-muted">
            {SAID[state]}
          </p>
        )}
        {state !== 'spent' && (
          <AskCloseLook
            working={state === 'working'}
            start={start}
            of="this photo"
            sends="this photo, its date and roughly where it was taken"
          />
        )}
      </>
    );
  }
  return (
    <section aria-label="Claude's close look" className="flex flex-col gap-2 border-t border-line pt-2.5">
      {note.said.length === 0 && note.signs.length === 0 && <p className="m-0 leading-snug">Claude named nothing it could see here.</p>}
      {note.said.map(({ label, text }) => (
        <p key={`${label} ${text}`} className="m-0 leading-snug text-fg-soft">
          <b className="font-semibold text-fg">{label}: </b>
          {text}
        </p>
      ))}
      {note.signs.length > 0 && (
        <div className="text-fg-soft">
          <b className="font-semibold text-fg">Signs to check:</b>
          <ul className="m-0 mt-1 flex list-disc flex-col gap-1 pl-4">
            {note.signs.map((sign) => (
              <li key={sign} className="leading-snug">
                {sign}
              </li>
            ))}
          </ul>
        </div>
      )}
      <p className="m-0 text-[12px] leading-snug text-fg-muted">
        Said by Claude, an AI model, for a person to check. Tested on bean leaves only: the disease it named was right 64 times of 66, and
        it was not sure of 1 sick leaf in 4.
      </p>
    </section>
  );
}
