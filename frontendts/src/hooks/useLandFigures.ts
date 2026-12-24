import { useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef } from 'react';
import { landLayer } from '@/lib/landMaps';
import type { MapLayer } from '@/lib/types';

const SAID_OF_LAND = ['field-taps', 'field-year', 'drone-cards', 'drone-card-answer'];

/** A map of the land that comes on the map was read after the fields and the questions of its photo were asked for: they are
 * asked again, and every field has its own figure on it (2026-12-24: on a farm seen for the first time that took a reload). */
export function useLandFigures(layers: readonly MapLayer[] | undefined) {
  const client = useQueryClient();
  const before = useRef<ReadonlySet<string> | null>(null);
  useEffect(() => {
    if (!layers) return;
    const came = new Set(
      layers.flatMap((layer) => {
        const land = landLayer(layer);
        return land && before.current && !before.current.has(layer.id) ? [land.photo] : [];
      }),
    );
    before.current = new Set(layers.map((layer) => layer.id));
    for (const photo of came) for (const said of SAID_OF_LAND) void client.invalidateQueries({ queryKey: [said, photo] });
  }, [client, layers]);
}
