import { type PointerEvent, useState } from 'react';

const W = 300;
const H = 100;
const TOP = 8;
const FOOT = 16; // the months
const MOST = 0.9; // NDVI of a full crop: every field's line is drawn against the same height
const LINE = '#8ca86a';

const at = (day: string) => Date.parse(`${day}T00:00:00Z`);
const said = (day: string, year = false) =>
  new Date(at(day)).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC', ...(year && { year: 'numeric' }) });

/** One field through the year: how green it was on every clear day of the last 13 months. */
export function FieldYear({ year }: { year: [string, number][] }) {
  const [picked, setPicked] = useState<number | null>(null);
  const from = at(year[0][0]);
  const to = at(year[year.length - 1][0]);
  const x = (day: string) => 4 + ((at(day) - from) / Math.max(1, to - from)) * (W - 8);
  const y = (value: number) => TOP + (1 - Math.min(1, Math.max(0, value / MOST))) * (H - TOP - FOOT);
  const shown = picked ?? year.length - 1;
  const [day, value] = year[shown];
  const months: number[] = [];
  const month = new Date(from);
  month.setUTCDate(1);
  for (month.setUTCMonth(month.getUTCMonth() + 1); month.getTime() < to; month.setUTCMonth(month.getUTCMonth() + 1))
    months.push(month.getTime());
  const greenest = year.reduce((best, one) => (one[1] > best[1] ? one : best));
  const pick = (event: PointerEvent<SVGSVGElement>) => {
    const box = event.currentTarget.getBoundingClientRect();
    const to_x = ((event.clientX - box.left) / box.width) * W;
    setPicked(year.reduce((near, one, i) => (Math.abs(x(one[0]) - to_x) < Math.abs(x(year[near][0]) - to_x) ? i : near), 0));
  };
  return (
    <figure className="m-0">
      <figcaption className="flex items-baseline justify-between gap-3 text-[14px] leading-snug">
        <span className="text-fg-muted">Through the year</span>
        <span className="tabular-nums" aria-hidden="true">
          <span className="font-semibold">NDVI {value.toFixed(2)}</span> <span className="text-[12px] text-fg-muted">{said(day)}</span>
        </span>
      </figcaption>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="mt-1 block w-full touch-pan-y"
        role="img"
        aria-label={`Greenness on ${year.length} clear days from ${said(year[0][0], true)} to ${said(year[year.length - 1][0], true)}. Greenest on ${said(greenest[0], true)} (NDVI ${greenest[1].toFixed(2)}), now ${year[year.length - 1][1].toFixed(2)}.`}
        onPointerMove={pick}
        onPointerDown={pick}
        onPointerLeave={() => setPicked(null)}
      >
        {[0, 0.45, 0.9].map((level) => (
          <line key={level} x1={4} x2={W - 4} y1={y(level)} y2={y(level)} stroke="currentColor" strokeOpacity={0.12} strokeWidth={1} />
        ))}
        {picked !== null && <line x1={x(day)} x2={x(day)} y1={TOP} y2={y(0)} stroke="currentColor" strokeOpacity={0.35} strokeWidth={1} />}
        <polyline
          points={year.map(([d, v]) => `${x(d).toFixed(1)},${y(v).toFixed(1)}`).join(' ')}
          fill="none"
          stroke={LINE}
          strokeWidth={2}
          strokeLinejoin="round"
          strokeLinecap="round"
        />
        <circle cx={x(day)} cy={y(value)} r={4} fill={LINE} stroke="var(--color-panel)" strokeWidth={2} />
        {months.map((start, i) =>
          i % 3 === 0 ? (
            <text
              key={start}
              x={4 + ((start - from) / Math.max(1, to - from)) * (W - 8)}
              y={H - 3}
              fontSize={10.5}
              fill="currentColor"
              fillOpacity={0.6}
              textAnchor="middle"
            >
              {new Date(start).toLocaleDateString('en-GB', { month: 'short', timeZone: 'UTC' })}
            </text>
          ) : null,
        )}
      </svg>
      <p className="m-0 mt-1 text-[12px] leading-snug text-fg-muted">
        {greenest === year[year.length - 1]
          ? `Greener now than on any of the ${year.length} clear days since ${said(year[0][0], true)}.`
          : `Greenest on ${said(greenest[0])}, NDVI ${greenest[1].toFixed(2)}. Seen on ${year.length} clear days.`}
      </p>
    </figure>
  );
}
