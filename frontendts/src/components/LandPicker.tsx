import { Check, ChevronDown } from 'lucide-react';
import type { Map as MLMap } from 'maplibre-gl';
import { drawerPadding, OURS } from '@/components/MapDrawer';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import type { LandChoice } from '@/hooks/useHiddenLayers';
import { landBounds, landCalled, landsOn, landWithin } from '@/lib/landMaps';
import { MOST_ZOOM } from '@/lib/showOutline';
import type { MapLayer } from '@/lib/types';

/** Whose land the figures are of: its name, and where the map can speak of more than one, the way to the others. The map goes to the
 * one that is chosen. `drawn`: offer only the land that has a map here. */
export function LandPicker({
  photo,
  layers,
  land,
  map,
  drawn = false,
  className = '',
}: {
  photo: string;
  layers: readonly MapLayer[];
  land: Pick<LandChoice, 'go'>;
  map: MLMap | null;
  drawn?: boolean;
  className?: string;
}) {
  const others = landsOn(layers, drawn);
  const name = landCalled(photo, layers);
  if (others.filter((one) => one !== photo).length === 0)
    return <span className={`truncate font-semibold text-fg ${className}`}>{name}</span>;
  const go = (one: string) => {
    land.go(one);
    const at = landBounds(layers, one);
    if (at) map?.fitBounds(at, { padding: drawerPadding() ?? 50, maxZoom: MOST_ZOOM, duration: 1000 }, OURS);
  };
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          aria-label={`${name}. Choose other land`}
          className={`relative inline-flex min-w-0 cursor-pointer items-center gap-1 rounded-md font-semibold text-fg after:absolute after:-inset-x-1 after:-inset-y-3 hover:text-caramel pointer-fine:after:-inset-y-1 ${className}`}
        >
          <span className="truncate">{name}</span>
          <ChevronDown className="size-3.5 shrink-0 text-fg-muted" aria-hidden="true" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="max-h-[50dvh] w-60 overflow-y-auto">
        {others.map((one) => (
          <DropdownMenuItem key={one} onSelect={() => go(one)} className="min-h-11 cursor-pointer items-center gap-2 pointer-fine:min-h-9">
            <Check className={`size-4 shrink-0 text-caramel ${one === photo ? '' : 'invisible'}`} aria-hidden="true" />
            <span className="min-w-0">
              <span className={`block truncate ${one === photo ? 'font-semibold' : ''}`}>{landCalled(one, layers)}</span>
              {landWithin(one) && <span className="block truncate text-xs text-muted-foreground tabular-nums">{landWithin(one)}</span>}
            </span>
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
