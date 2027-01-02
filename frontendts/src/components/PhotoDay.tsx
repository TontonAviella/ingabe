import { useState } from 'react';
import { Trouble } from '@/components/Trouble';
import { usePhotoDay, useSayPhotoDay } from '@/hooks/usePhotoDay';
import { TEXT_BUTTON } from '@/lib/landButtons';
import { useMayEdit } from '@/lib/mayEdit';

/** Which day a photo shows, under its name in Layers. Until 2026-12-22 the day was asked on the card of a field a person
 * had outlined, where nobody looks for it. The day the file or the drone's own photos give is offered, and becomes the
 * photo's day only when a person takes it. */
export function PhotoDay({ layerId, name }: { layerId: string; name: string }) {
  const mayEdit = useMayEdit();
  const { data } = usePhotoDay(layerId);
  const say = useSayPhotoDay(layerId);
  const [typed, setTyped] = useState<string | null>(null); // null: nobody is changing the day
  if (!data || (!mayEdit && !data.said)) return null;
  // the reader's own day, not the server's: just after midnight in Kigali it is still yesterday in UTC
  const now = new Date();
  const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
  const offered = data.file_day?.day ?? null;
  const keep = (day: string) => say.mutate(day, { onSuccess: () => setTyped(null) });
  return (
    <div className="-mt-1 flex flex-wrap items-center gap-x-1 pb-1 pl-[30px] text-[12.5px] text-fg-muted">
      {typed === null ? (
        <>
          <span className={offered ? 'basis-full' : ''}>{data.said ? `Flown ${data.said}` : data.file_day?.said}</span>
          {offered && (
            <button
              type="button"
              className={`${TEXT_BUTTON} -ml-2`}
              aria-label="Yes, it was flown that day"
              disabled={say.isPending}
              onClick={() => keep(offered)}
            >
              Yes
            </button>
          )}
          {mayEdit && (
            <button
              type="button"
              className={TEXT_BUTTON}
              aria-label={
                data.said
                  ? `Change the day ${name} was flown`
                  : offered
                    ? `Another day: say when ${name} was flown`
                    : `Say the day ${name} was flown`
              }
              onClick={() => setTyped(data.flown_on ?? '')}
            >
              {data.said ? 'Change' : offered ? 'Another day' : 'Say the day'}
            </button>
          )}
        </>
      ) : (
        <form
          className="flex flex-wrap items-center gap-x-1"
          onSubmit={(e) => {
            e.preventDefault();
            if (typed && !say.isPending) keep(typed);
          }}
        >
          <label className="flex items-center gap-2">
            Flown on
            <input
              type="date"
              className="min-h-11 rounded-[12px] border border-white/10 bg-raised px-3 text-[13px] text-fg pointer-fine:min-h-9"
              max={today}
              value={typed}
              onChange={(e) => setTyped(e.target.value)}
            />
          </label>
          <button type="submit" className={TEXT_BUTTON} disabled={!typed || say.isPending}>
            Save
          </button>
          <button type="button" className={TEXT_BUTTON} onClick={() => setTyped(null)}>
            Cancel
          </button>
        </form>
      )}
      {say.error && <Trouble className="basis-full">{say.error.message}</Trouble>}
    </div>
  );
}
