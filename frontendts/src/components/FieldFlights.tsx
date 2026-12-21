import type { FieldFlight } from '@/hooks/useFieldTaps';

/** One field on every flight of its place, oldest first, in the server's own words. Nothing here says better or worse:
 * the flights stand side by side. The day of a photo is said and changed under the photo, in Layers. */
export function FieldFlights({
  flights,
  note,
  notToldApart = 0,
}: {
  flights: FieldFlight[];
  note?: string;
  /** Photos of this place added the same day with no flight day: the reader is told how to set them apart. */
  notToldApart?: number;
}) {
  if (flights.length === 0 && notToldApart === 0) return null;
  return (
    <div className="flex flex-col gap-1 border-white/10 border-t pt-2">
      {flights.length > 0 && (
        <>
          <span className="font-semibold text-[12.5px]" title={note}>
            This field on each flight
          </span>
          <ul className="m-0 flex list-none flex-col gap-0.5 p-0">
            {flights.map((flight, index) => (
              <li
                key={`${index}|${flight.day}|${flight.photo}`}
                className={`text-[12.5px] leading-snug ${flight.this ? 'text-fg' : 'text-fg-soft'}`}
                title={flight.photo}
              >
                <span className={flight.this ? 'font-semibold' : ''}>
                  {flight.day_said}
                  {flight.this ? ' (this photo)' : ''}
                </span>
                {`: ${flight.said}`}
              </li>
            ))}
          </ul>
          {note && <span className="text-[12px] text-fg-muted">{note}</span>}
        </>
      )}
      {notToldApart > 0 && (
        <span className="text-[12px] text-fg-muted">
          {notToldApart === 1 ? '1 other photo of this place was' : `${notToldApart} other photos of this place were`} added the same day.
          If they are other flights, say in Layers which day each photo was flown, and they are set side by side here.
        </span>
      )}
    </div>
  );
}
