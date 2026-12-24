import { type ReactNode, useId } from 'react';

// What a map of the land measures, drawn: plants that grow out of the colour strip from bare ground to thick, leaves that fill with
// water, drops that fill, a hill that gets steeper. The place's own reading stands in full light among the lower and the higher ones,
// so it is understood before a figure is read (Roger, 2026-12-24: "it capture the whole story ... you can teach even child").
//
// The level it stands at comes towards the eye (Roger, the same day: "emphasize to show the stage or level that data is at ... come
// over closer to User eyes") by its size, its sharp edges and its own depth of colour, as the nearest plant in a field does; the others
// stand back in the haze, before far hills. Nothing glows: "very artistic that blends in with natural ... color doesn't shine too bright
// but get attention" (Roger). The colours are the strip's own, with sun on one side and shade on the other.
//
// A drawing says where on the strip a reading lies and nothing more: it is no picture of one crop, and no figure of its own.

/** land_maps.MAPS */
export type LandKey = 'plants' | 'growth' | 'leaf_water' | 'soil_moisture' | 'slope';

export const isLandKey = (key: string | undefined): key is LandKey =>
  key === 'plants' || key === 'growth' || key === 'leaf_water' || key === 'soil_moisture' || key === 'slope';

const WIDE = 386;
const GROUND = 120; // where the strip begins
const STRIP = 9;
const HIGH = GROUND + STRIP + 8;
const NEAR = 1.45; // how much larger the one in the light stands
const WATER = '#6b9bae';
const SUN = '#f0e2b6'; // what the light side of a thing turns towards
const SHADE = '#14201a';
const EARTH = '#6b5442';
const IVORY = '#e9e0cc';

const between = (value: number, low: number, high: number) => Math.min(high, Math.max(low, value));
/** Rounded, so the markup stays short and the same everywhere. */
const r = (value: number) => Math.round(value * 10) / 10;

/** `colour` turned this far (0 to 1) towards another. */
function towards(colour: string, other: string, share: number): string {
  const part = (of: string, i: number) => Number.parseInt(of.slice(i, i + 2), 16);
  return `#${[1, 3, 5]
    .map((i) =>
      Math.round(part(colour, i) + (part(other, i) - part(colour, i)) * share)
        .toString(16)
        .padStart(2, '0'),
    )
    .join('')}`;
}

/** The strip's colour this far along it (0 to 1). */
const colourAt = (colours: readonly string[], along: number) => colours[between(Math.floor(along * colours.length), 0, colours.length - 1)];

/** A leaf from its stalk upwards, its tip `bend` to one side. */
const leafPath = (long: number, wide: number, bend = 0) =>
  `M0 0C${r(-wide)} ${r(-long * 0.24)} ${r(-wide * 0.86 + bend * 0.5)} ${r(-long * 0.74)} ${r(bend)} ${r(-long)}C${r(wide * 0.8 + bend * 0.5)} ${r(-long * 0.72)} ${r(wide)} ${r(-long * 0.26)} 0 0Z`;
/** The half of it on one side of its middle vein. */
const halfLeaf = (long: number, wide: number, bend: number) =>
  `M0 0C${r(wide)} ${r(-long * 0.26)} ${r(wide * 0.8 + bend * 0.5)} ${r(-long * 0.72)} ${r(bend)} ${r(-long)}Q${r(bend * 0.25)} ${r(-long * 0.5)} 0 0Z`;

const dropPath = (size: number) =>
  `M0 ${r(-size * 1.55)}C${r(size * 0.5)} ${r(-size * 0.75)} ${size} ${r(-size * 0.35)} ${size} ${r(size * 0.15)}A${size} ${size} 0 1 1 ${-size} ${r(size * 0.15)}C${-size} ${r(-size * 0.35)} ${r(-size * 0.5)} ${r(-size * 0.75)} 0 ${r(-size * 1.55)}Z`;

/** A leaf with the sun on its upper half and its middle vein. */
function Leaf({ long, wide, bend, colour }: { long: number; wide: number; bend: number; colour: string }) {
  return (
    <>
      <path d={leafPath(long, wide, bend)} fill={towards(colour, SUN, 0.2)} />
      <path d={halfLeaf(long, wide, bend)} fill={towards(colour, SHADE, 0.16)} />
      <path
        d={`M0 0Q${r(bend * 0.25)} ${r(-long * 0.5)} ${r(bend * 0.9)} ${r(-long * 0.9)}`}
        fill="none"
        stroke={towards(colour, SUN, 0.5)}
        strokeWidth={0.6}
        opacity={0.7}
      />
    </>
  );
}

/** A plant that is no crop in particular: `size` 0 is bare ground, 1 as thick as it gets. `lean`: which way it leans, -1 to 1, so that
 * no two stand alike. `ghost`: its outline alone, how it was before. */
function Plant({
  x,
  y,
  size,
  colour,
  lean = 0,
  ghost = false,
}: {
  x: number;
  y: number;
  size: number;
  colour: string;
  lean?: number;
  ghost?: boolean;
}) {
  if (size <= 0.02) return null;
  const tall = 8 + 50 * size;
  const pairs = size < 0.2 ? 1 : size < 0.5 ? 2 : size < 0.8 ? 3 : 4;
  /** How far the stem has leaned over at this height. */
  const over = (high: number) => lean * 5 * size * (high / tall) ** 2;
  const leaf = (key: string, high: number, turn: number, long: number) => {
    const wide = long * 0.27;
    const bend = turn === 0 ? lean * 2 : -Math.sign(turn) * long * 0.12; // their tips turn up to the light
    return (
      <g key={key} transform={`translate(${r(x + over(high))} ${r(y - high)}) rotate(${r(turn)})`}>
        {ghost ? (
          <path d={leafPath(long, wide, bend)} fill="none" stroke={IVORY} strokeWidth={0.9} strokeDasharray="2 2.6" opacity={0.65} />
        ) : (
          <Leaf long={long} wide={wide} bend={bend} colour={colour} />
        )}
      </g>
    );
  };
  return (
    <g>
      <path
        d={`M${r(x)} ${y}Q${r(x)} ${r(y - tall * 0.5)} ${r(x + over(tall))} ${r(y - tall)}`}
        fill="none"
        stroke={ghost ? IVORY : towards(colour, EARTH, 0.35)}
        strokeWidth={r(ghost ? 0.8 : 1.3 + 1.2 * size)}
        opacity={ghost ? 0.5 : 1}
        strokeLinecap="round"
      />
      {Array.from({ length: pairs }, (_, i) => {
        const high = (tall * (i + 0.7)) / (pairs + 0.25);
        const long = (10 + 25 * size) * (1 - 0.13 * i);
        // the two of a pair do not leave the stem at one height
        return [
          leaf(`l${i}`, high, -68 + 10 * i + lean * 6, long),
          leaf(`r${i}`, high + (tall * 0.3) / pairs, 64 - 9 * i + lean * 6, long * 0.94),
        ];
      })}
      {leaf('top', tall - 2, lean * 10, 8 + 16 * size)}
    </g>
  );
}

/** A standing leaf with water in it up to `full` (0 to 1). */
function WetLeaf({
  x,
  y,
  full,
  colour,
  long = 62,
  lit = false,
}: {
  x: number;
  y: number;
  full: number;
  colour: string;
  long?: number;
  lit?: boolean;
}) {
  const inside = useId();
  const wide = long * 0.31;
  const bend = long * 0.06;
  const top = r(-long * full);
  const across = `M${r(-wide * 2)} ${top}q${r(wide / 2)} -3 ${r(wide)} 0t${r(wide)} 0t${r(wide)} 0t${r(wide)} 0`;
  return (
    <g transform={`translate(${r(x)} ${y})`}>
      <clipPath id={inside}>
        <path d={leafPath(long, wide, bend)} />
      </clipPath>
      <path d={leafPath(long, wide, bend)} fill="#26302a" />
      <path d={halfLeaf(long, wide, bend)} fill="#1f2823" />
      <g clipPath={`url(#${inside})`}>
        <path d={`${across}V2H${r(-wide * 2)}Z`} fill={colour} />
        <path d={halfLeaf(long, wide, bend)} fill={SHADE} opacity={full > 0.06 ? 0.18 : 0} />
        <path d={across} fill="none" stroke={towards(colour, SUN, 0.45)} strokeWidth={1} opacity={0.8} />
        {lit &&
          // the side veins, for the one that is near enough to see them
          [0.2, 0.36, 0.52, 0.68].map((at) => (
            <path
              key={at}
              d={`M${r(bend * at * at)} ${r(-long * at)}q${r(-wide * 0.5)} ${r(-long * 0.05)} ${r(-wide)} ${r(-long * 0.16)}M${r(bend * at * at)} ${r(-long * at)}q${r(wide * 0.5)} ${r(-long * 0.05)} ${r(wide)} ${r(-long * 0.16)}`}
              fill="none"
              stroke={IVORY}
              strokeWidth={0.5}
              opacity={0.32}
            />
          ))}
      </g>
      <path d={leafPath(long, wide, bend)} fill="none" stroke="#8fa58f" strokeWidth={1.2} />
      <path
        d={`M0 0Q${r(bend * 0.25)} ${r(-long * 0.5)} ${r(bend * 0.9)} ${r(-long * 0.92)}`}
        fill="none"
        stroke={IVORY}
        strokeWidth={0.8}
        opacity={0.45}
      />
    </g>
  );
}

/** Drops over each other, the lowest first, as many of them full as the soil is wet; the last one as far as it goes. */
function Drops({
  x,
  y,
  full,
  count = 5,
  size = 5.6,
  step = 15.5,
}: {
  x: number;
  y: number;
  full: number;
  count?: number;
  size?: number;
  step?: number;
}) {
  const inside = useId();
  return (
    <g>
      {Array.from({ length: count }, (_, i) => {
        const level = between(full * count - i, 0, 1);
        const high = size * 2.7;
        return (
          <g key={i} transform={`translate(${r(x)} ${r(y - i * step)})`}>
            <path d={dropPath(size)} fill="none" stroke="#7d6f60" strokeWidth={1.1} />
            {level > 0 && (
              <>
                <clipPath id={`${inside}${i}`}>
                  <rect x={-size - 1} y={r(size * 1.15 - high * level)} width={2 * size + 2} height={r(high * level)} />
                </clipPath>
                <path d={dropPath(size)} fill={WATER} clipPath={`url(#${inside}${i})`} />
                {/* the light on its round side */}
                <path
                  d={`M${r(-size * 0.55)} ${r(size * 0.35)}A${r(size * 0.62)} ${r(size * 0.62)} 0 0 0 ${r(size * 0.05)} ${r(size * 0.8)}`}
                  fill="none"
                  stroke={SUN}
                  strokeWidth={r(size * 0.16)}
                  strokeLinecap="round"
                  opacity={0.5}
                />
              </>
            )}
          </g>
        );
      })}
    </g>
  );
}

/** How high a hillside is `x` along the strip when it gets steeper from flat to 40 m in every 100 m: the strip's own scale, so the hill
 * is as steep in the drawing as it says. */
const hillAt = (x: number) => (0.4 * x * x) / (2 * WIDE);

/** A piece of the hillside: its earth, the lines the rain follows round a hill, and the grass on top. */
function Hill({ from, to, y, colour }: { from: number; to: number; y: number; colour: string }) {
  const steps = Array.from({ length: 9 }, (_, i) => from + ((to - from) * i) / 8);
  const line = (share: number) => steps.map((x, i) => `${i ? 'L' : 'M'}${r(x)} ${r(y - (2 + hillAt(x)) * share)}`).join('');
  return (
    <>
      <path d={`${line(1)}L${r(to)} ${y}L${r(from)} ${y}Z`} fill={colour} />
      {[0.72, 0.44, 0.2].map((share) => (
        <path key={share} d={line(share)} fill="none" stroke={SHADE} strokeWidth={0.8} opacity={0.22} />
      ))}
      <path d={line(1)} fill="none" stroke="#7f9465" strokeWidth={2.2} />
    </>
  );
}

/** How large the plant is that far along the growth strip: where it "stayed the same" it is as large as its ghost. */
const BEFORE = 0.42;
const grownTo = (along: number) => between(BEFORE + (along * 6 - 1.5) * 0.13, 0.12, 1);
const plantSize = (along: number) => between((along - 0.125) / 0.85, 0, 1);

/** One reading drawn at x: the thing itself, larger, fuller or thicker the further along the strip it lies. */
function One({ of, x, along, colours, lit = false }: { of: LandKey; x: number; along: number; colours: readonly string[]; lit?: boolean }) {
  const own = colourAt(colours, along);
  // the greens of the strip are dark on the dark card: the one that counts has a little sun on it
  const green = lit ? towards(own, SUN, 0.1) : own;
  const lean = lit ? 0.35 : Math.sin(x * 1.7) * 0.8;
  if (of === 'plants') return <Plant x={x} y={GROUND + 1} size={plantSize(along)} colour={green} lean={lean} />;
  if (of === 'growth')
    return (
      <>
        <Plant x={x} y={GROUND + 1} size={grownTo(along)} colour={green} lean={lean} />
        <Plant x={x} y={GROUND + 1} size={BEFORE} colour={green} ghost />
      </>
    );
  if (of === 'leaf_water') return <WetLeaf x={x} y={GROUND - 3} full={0.04 + 0.9 * along} colour={WATER} lit={lit} />;
  return <Drops x={x} y={GROUND - 12} full={along} count={4} size={7} step={19.5} />;
}

const APART: Record<LandKey, number> = { plants: 27.5, growth: 42, leaf_water: 38.6, soil_moisture: 42, slope: 0 };
/** Nothing stands this near the one in the light: it would be drawn over. */
const ROOM: Record<LandKey, number> = { plants: 27, growth: 36, leaf_water: 34, soil_moisture: 26, slope: 0 };

const FAR_HILLS = `M0 ${GROUND}V72C30 60 52 58 84 66S140 84 176 70S236 44 276 52S340 74 ${WIDE} 58V${GROUND}Z`;
const NEAR_HILLS = `M0 ${GROUND}V96C40 84 70 90 104 96S168 104 206 92S282 78 316 88S362 96 ${WIDE} 90V${GROUND}Z`;

/** The key's strip with what it measures growing out of it, and this land's own reading in the light. `at`: how far along the strip that
 * lies, 0 to 1; null when the land has no figure. `level`: from where to where on the strip its level goes. For the eye alone: the figure
 * and its words stand beside it. */
export function LandScene({
  of,
  colours,
  at,
  level = null,
}: {
  of: LandKey;
  colours: readonly string[];
  at: number | null;
  level?: readonly [number, number] | null;
}) {
  const round = useId();
  const haze = useId();
  const [from, to] = level ? [level[0] * WIDE, level[1] * WIDE] : [0, 0];
  const mark = at === null ? null : between(at * WIDE, 6, WIDE - 6);
  // outlines fade more than whole plants do
  const [near, far] = of === 'leaf_water' || of === 'soil_moisture' ? [0.6, 0.45] : [0.5, 0.34];
  const faint = (x: number) => (mark === null ? 0.8 : Math.abs(x - mark) < 60 ? near : far);
  const apart = APART[of];
  const places = apart ? Array.from({ length: Math.floor(WIDE / apart) }, (_, i) => (i + 0.5) * (WIDE / Math.floor(WIDE / apart))) : [];
  let drawn: ReactNode;
  if (of === 'slope') {
    const band = WIDE / colours.length;
    const inLevel = (i: number) => (i + 0.5) * band > from && (i + 0.5) * band < to;
    drawn = (
      <>
        {colours.map((colour, i) => (
          <g key={i} opacity={inLevel(i) ? 1 : 0.3}>
            <Hill from={i * band} to={(i + 1) * band} y={GROUND} colour={colour} />
          </g>
        ))}
        {mark !== null && (
          <g
            key={`${of} ${at}`}
            className="animate-step-forward motion-reduce:animate-none"
            style={{ transformOrigin: `${r(mark)}px ${r(GROUND - hillAt(mark))}px` }}
          >
            <path
              d={dropPath(10)}
              fill={WATER}
              transform={`translate(${r(mark)} ${r(GROUND - hillAt(mark) - 17)}) rotate(${r((Math.atan(0.4 * (mark / WIDE)) * 180) / Math.PI + 14)})`}
            />
          </g>
        )}
      </>
    );
  } else
    drawn = (
      <>
        <path d={NEAR_HILLS} fill={`url(#${haze})`} opacity={0.65} />
        <g style={mark === null ? undefined : { filter: 'blur(0.6px)' }}>
          {places.map((x) =>
            mark !== null && Math.abs(x - mark) < ROOM[of] ? null : (
              <g key={x} opacity={faint(x)}>
                <One of={of} x={x} along={x / WIDE} colours={colours} />
              </g>
            ),
          )}
        </g>
        {mark !== null && at !== null && (
          <>
            {/* the ground it stands on */}
            <path
              d={`M${r(mark - 30)} ${GROUND}Q${r(mark - 12)} ${GROUND - 7} ${r(mark + 2)} ${GROUND - 6}T${r(mark + 32)} ${GROUND}Z`}
              fill={towards(EARTH, SHADE, 0.35)}
            />
            {/* keyed by the reading: another day or another map brings it forward anew */}
            <g
              key={`${of} ${at}`}
              className="animate-step-forward motion-reduce:animate-none"
              style={{ transformOrigin: `${r(mark)}px ${GROUND}px` }}
            >
              <g transform={`translate(${r(mark)} ${GROUND}) scale(${NEAR}) translate(${r(-mark)} ${-GROUND})`}>
                <One of={of} x={mark} along={at} colours={colours} lit />
              </g>
            </g>
          </>
        )}
      </>
    );
  return (
    <svg viewBox={`0 0 ${WIDE} ${HIGH}`} className="block h-auto w-full" aria-hidden="true" data-testid={`scene-${of}`}>
      {/* far hills: it is a piece of land, not a chart */}
      <linearGradient id={haze}>
        <stop offset="0" stopColor="#232a2a" stopOpacity={0} />
        <stop offset="0.16" stopColor="#232a2a" />
        <stop offset="0.84" stopColor="#232a2a" />
        <stop offset="1" stopColor="#232a2a" stopOpacity={0} />
      </linearGradient>
      <path d={FAR_HILLS} fill={`url(#${haze})`} opacity={0.5} />
      {drawn}
      <clipPath id={round}>
        <rect y={GROUND} width={WIDE} height={STRIP} rx={STRIP / 2} />
      </clipPath>
      <g clipPath={`url(#${round})`} opacity={level ? 0.55 : 1}>
        {colours.map((colour, i) => (
          <rect key={i} x={r((WIDE / colours.length) * i)} y={GROUND} width={r(WIDE / colours.length + 0.6)} height={STRIP} fill={colour} />
        ))}
      </g>
      {level && (
        // its own level's part of the strip, in full colour and a little higher than the rest
        <>
          <clipPath id={`${round}own`}>
            <rect x={r(from + 1)} y={GROUND - 1} width={r(to - from - 2)} height={STRIP + 4} rx={4} />
          </clipPath>
          <rect x={r(from - 1)} y={GROUND - 1} width={r(to - from + 2)} height={STRIP + 5} rx={5} fill="var(--color-panel)" />
          <g clipPath={`url(#${round}own)`}>
            {colours.map((colour, i) => (
              <rect
                key={i}
                x={r((WIDE / colours.length) * i)}
                y={GROUND - 1}
                width={r(WIDE / colours.length + 0.6)}
                height={STRIP + 5}
                fill={colour}
              />
            ))}
          </g>
        </>
      )}
      {mark !== null && (
        <>
          <rect x={r(mark - 3)} y={GROUND - 3} width={6} height={STRIP + 8} rx={3} fill="var(--color-panel)" />
          <rect x={r(mark - 1.4)} y={GROUND - 3} width={2.8} height={STRIP + 8} rx={1.4} fill={IVORY} />
        </>
      )}
    </svg>
  );
}

/** One reading alone, small: for a button or beside a line of words. Without a figure (`at` null) it is the thing half way, in grey. */
export function LandGlyph({
  of,
  colours,
  at,
  className = 'size-9',
}: {
  of: LandKey;
  colours: readonly string[];
  at: number | null;
  className?: string;
}) {
  const along = at ?? 0.5;
  const tilt = r((Math.atan(0.4 * along) * 180) / Math.PI);
  return (
    <svg viewBox="0 0 72 72" className={`block shrink-0 ${at === null ? 'opacity-35 grayscale' : ''} ${className}`} aria-hidden="true">
      {(of === 'plants' || of === 'growth') && (
        <>
          <g transform={`translate(36 66) scale(0.86) translate(-36 ${-(GROUND + 1)})`}>
            <One of={of} x={36} along={along} colours={colours} lit />
          </g>
          <path d="M14 67H58" stroke={colourAt(colours, 0)} strokeWidth={3.5} strokeLinecap="round" />
        </>
      )}
      {of === 'leaf_water' && <WetLeaf x={36} y={67} full={0.04 + 0.9 * along} colour={WATER} />}
      {of === 'soil_moisture' && (
        <>
          <Drops x={22} y={56} full={between(along * 2, 0, 1)} count={2} size={9.5} step={28} />
          <Drops x={50} y={56} full={between(along * 2 - 1, 0, 1)} count={2} size={9.5} step={28} />
        </>
      )}
      {of === 'slope' && (
        <>
          <path d={`M4 66L68 66V${r(54 - 64 * 0.4 * along)}L4 54Z`} fill={colourAt(colours, along)} />
          <path d={dropPath(9)} fill={WATER} transform={`translate(38 ${r(54 - 34 * 0.4 * along - 15)}) rotate(${r(tilt + 14)})`} />
        </>
      )}
    </svg>
  );
}
