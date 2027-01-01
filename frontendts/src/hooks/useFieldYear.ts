import { useQuery } from '@tanstack/react-query';
import type { Geometry } from 'geojson';
import { sendJson } from '@/lib/apiJson';
import { askWhileAway } from '@/lib/serverAway';

export interface FieldThrough {
  /** How green it was (NDVI) on each clear day of the last 13 months, oldest first; null until the satellites were read. */
  year: [day: string, ndvi: number][] | null;
  /** How much greener it became, on the days of the growth map: "+0.37". */
  growth_said?: string | null;
  growth_note?: string | null;
  slope_said: string | null;
  slope_note: string | null;
}

/** What the satellites' kept readings say of one field: its year and its slope. */
export function useFieldYear(photoId: string | undefined, outline: Geometry | undefined): FieldThrough | undefined {
  return useQuery({
    queryKey: ['field-year', photoId, outline],
    queryFn: () => sendJson<FieldThrough>(`/api/layer/${photoId}/field-year`, 'POST', outline),
    enabled: !!photoId && outline?.type === 'Polygon',
    staleTime: 10 * 60_000,
    retry: askWhileAway, // the card is whole without it
  }).data;
}
