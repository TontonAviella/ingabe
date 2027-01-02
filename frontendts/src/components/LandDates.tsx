import { CalendarDays, Loader2 } from 'lucide-react';
import type { LandDay } from '@/hooks/useLandDay';

// The date on a map of the land, and choosing another (Roger, 2026-12-24: "what if someone can choose to change the dates and the
// numbers changes based on what's that date holds in satellites data"). Only days with a picture of the whole farm are here: a
// cloudy day is not a choice that disappoints when it is pressed.

const MONTH = new Intl.DateTimeFormat('en-GB', { month: 'short', year: 'numeric', timeZone: 'UTC' });

const monthOf = (day: string) => MONTH.format(new Date(`${day}T00:00:00Z`));

/** The days by their month, newest first: "23" of October 2026; ten days are "11-20". */
function byMonth(days: { day: string; when: string }[]) {
  const months: { name: string; days: { day: string; when: string; short: string }[] }[] = [];
  for (const one of days) {
    const name = monthOf(one.day);
    if (months.at(-1)?.name !== name) months.push({ name, days: [] });
    months.at(-1)?.days.unshift({ ...one, short: one.when.split(' ')[0] });
  }
  return months;
}

/** The date in the key: a button where there are earlier days to choose. */
export function DateButton({
  when,
  dates,
  open,
  onPress,
  className = '',
}: {
  when: string;
  dates: LandDay;
  open: boolean;
  onPress: () => void;
  className?: string;
}) {
  const fresh = dates.isNew && !dates.day;
  return (
    <button
      type="button"
      aria-expanded={open}
      aria-label={`${when}${fresh ? ', new since your last visit' : ''}. Choose another date`}
      onClick={onPress}
      // a finger's width around it, in the room the line has
      className={`inline-flex shrink-0 cursor-pointer items-center gap-1 rounded-md after:absolute after:-inset-y-1.5 after:inset-x-0 text-[11.5px] tabular-nums hover:text-fg ${dates.day ? 'font-semibold text-caramel' : 'font-medium text-fg-soft'} ${className}`}
    >
      {dates.reading ? (
        <Loader2 className="size-3 animate-spin" aria-hidden="true" />
      ) : (
        <CalendarDays className="size-3" aria-hidden="true" />
      )}
      {when}
      {fresh && <span className="font-semibold text-kivu">new</span>}
    </button>
  );
}

const CHIP =
  'cursor-pointer rounded-md border px-1.5 text-[11.5px] leading-none tabular-nums min-h-11 min-w-11 pointer-fine:min-h-6 pointer-fine:min-w-0';
const chip = (on: boolean) =>
  `${CHIP} ${on ? 'border-caramel/70 bg-caramel/15 font-semibold text-caramel' : 'border-white/10 text-fg-soft hover:border-white/25 hover:text-fg'}`;

/** The days to choose from: the ones people ask for by name, then every day there is. */
export function DateChoice({ dates, onChosen }: { dates: LandDay; onChosen: () => void }) {
  const { days, day } = dates;
  const choose = (next: string | null) => {
    dates.choose(next);
    onChosen();
  };
  if (!days) return null;
  return (
    <div role="group" aria-label="Choose a date" className="mt-2 flex flex-col gap-2 border-t border-white/[0.07] pt-2">
      <div className="grid grid-cols-2 gap-1">
        <button type="button" aria-pressed={!day} className={`${chip(!day)} py-1.5 text-left`} onClick={() => choose(null)}>
          Newest
          <span className="mt-1 block text-[10.5px] font-normal text-fg-muted">
            {days.newest}
            {dates.isNew && ', new since your last visit'}
          </span>
        </button>
        {days.quick.map((one) => (
          <button
            key={one.day}
            type="button"
            aria-pressed={day === one.day}
            className={`${chip(day === one.day)} py-1.5 text-left`}
            onClick={() => choose(one.day)}
          >
            {one.says}
            <span className="mt-1 block text-[10.5px] font-normal text-fg-muted">{one.when}</span>
          </button>
        ))}
      </div>
      {days.months ? (
        <div className="flex max-h-36 flex-wrap gap-1 overflow-y-auto">
          {days.days.map((one) => (
            <button
              key={one.day}
              type="button"
              aria-pressed={day === one.day}
              aria-label={one.when}
              className={chip(day === one.day)}
              onClick={() => choose(one.day)}
            >
              {monthOf(one.day)}
            </button>
          ))}
        </div>
      ) : (
        <ul className="m-0 flex max-h-36 list-none flex-col gap-1 overflow-y-auto p-0 pr-1">
          {byMonth(days.days).map((month) => (
            <li key={month.name} className="flex items-baseline gap-2">
              <span className="w-14 shrink-0 text-[11px] text-fg-muted">{month.name}</span>
              <span className="flex flex-wrap gap-1">
                {month.days.map((one) => (
                  <button
                    key={one.day}
                    type="button"
                    aria-pressed={day === one.day}
                    aria-label={one.when}
                    className={chip(day === one.day)}
                    onClick={() => choose(one.day)}
                  >
                    {one.short}
                  </button>
                ))}
              </span>
            </li>
          ))}
        </ul>
      )}
      <p className="m-0 text-[10.5px] leading-snug text-fg-subtle">
        {days.reading && <span className="block text-fg-muted">Earlier dates are still being read from the satellite.</span>}
        {days.note}
      </p>
    </div>
  );
}
