import { Marker, type Map as MLMap } from 'maplibre-gl';
import { useEffect, useRef } from 'react';
import { drawerPadding } from '@/components/MapDrawer';

/** A place marked on the map: its picture shows while a pointer rests on the mark, and a tap opens it. */
export interface Pin {
  key: string;
  lon: number;
  lat: number;
  picture: string;
  badge: string | null;
  title: string;
}

/** Marks places on the map for as long as they are given. They are part of the map, so they stay on their coordinates
 * as it moves, zooms or tilts. `opened`: the one whose words are being read. (The styles are in index.css.) */
export function usePinned<P extends Pin>(map: MLMap | null, pins: P[], onTap: (pin: P) => void, opened: string | null = null) {
  const marks = useRef(new Map<string, HTMLElement>());
  useEffect(() => {
    if (!map || pins.length === 0) return;
    const markers = pins.map((pin) => {
      const mark = document.createElement('button');
      mark.type = 'button';
      mark.className = 'close-look-bubble';
      mark.setAttribute('aria-label', `${pin.title}: open what the close look saw`);
      const img = document.createElement('img');
      img.src = pin.picture;
      img.alt = '';
      img.loading = 'lazy';
      mark.append(img);
      if (pin.badge) {
        const badge = document.createElement('span');
        badge.className = 'close-look-badge';
        badge.textContent = pin.badge;
        mark.append(badge);
      }
      mark.addEventListener('click', (e) => {
        e.stopPropagation();
        onTap(pin);
      });
      marks.current.set(pin.key, mark);
      return new Marker({ element: mark, anchor: 'center' }).setLngLat([pin.lon, pin.lat]).addTo(map);
    });
    return () => {
      for (const marker of markers) marker.remove();
      marks.current.clear();
    };
  }, [map, pins, onTap]);
  // biome-ignore lint/correctness/useExhaustiveDependencies: marks made anew show which of them is open too
  useEffect(() => {
    for (const [key, mark] of marks.current) mark.toggleAttribute('data-open', key === opened);
  }, [opened, pins, map]);
}

/** Brings a place to the middle of what is free of the map. */
export function centreOn(map: MLMap, { lon, lat }: Pick<Pin, 'lon' | 'lat'>) {
  const room = drawerPadding();
  map.easeTo({ center: [lon, lat], offset: room ? [0, (room.top - room.bottom) / 2] : [0, 0], duration: 400 });
}
