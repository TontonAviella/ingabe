import type { AdminLevel } from '@/hooks/useRwandaApi';
import { formatWeek } from '@/lib/adminLevels';

type Props = Record<string, unknown> | null | undefined;

/** Names the unit under the pointer and what it belongs to. A district also gets its latest NDVI; a sector, cell or
 * village does not: that number is its whole district's, and beside a village's name it reads as the village's own.
 * Projects of industries without vegetation analysis (Telecom) get the names only. */
export function AdminUnitTooltip({
  district,
  unit,
  x,
  y,
  vegetation = true,
}: {
  district: Props;
  unit?: Props;
  x: number;
  y: number;
  vegetation?: boolean;
}) {
  if (!district) return null;
  const level = unit?.level as AdminLevel | undefined;
  const parents = unit ? [unit.cell, unit.sector].filter(Boolean).join(', ') : '';
  const ndvi = district.mean_ndvi;
  const week = formatWeek(district.week_start as string | null | undefined);
  return (
    <div
      className="pointer-events-none absolute z-10 max-w-64 rounded-[12px] border border-line bg-panel/95 px-3 py-2 text-[12px] text-fg shadow-lg"
      style={{ left: x + 10, top: y + 10 }}
    >
      <div className="font-semibold">{unit && level ? `${unit.name} ${level}` : `${district.district} district`}</div>
      {unit && level ? (
        <div className="text-fg-muted">
          {parents ? `${parents}, ` : ''}
          {String(district.district)} district
        </div>
      ) : vegetation ? (
        <div className="text-fg-muted">
          {typeof ndvi === 'number'
            ? `Greenness (NDVI) ${ndvi.toFixed(2)}: ${String(district.ndvi_label).toLowerCase()}${week ? `, week of ${week}` : ''}`
            : 'No greenness measured yet'}
        </div>
      ) : null}
    </div>
  );
}
