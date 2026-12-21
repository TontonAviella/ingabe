import { type MapLayerMouseEvent, type Map as MLMap, Popup } from 'maplibre-gl';
import { useCallback, useEffect, useRef, useState } from 'react';
import { panelOffset } from '@/components/CardAnswer';
import type { DroneCardAnswer } from '@/hooks/useDroneCards';

/** The open answer's outlines on the map (drawn by DroneCards). */
export const ANSWER_SOURCE = 'drone-card-overlay';
export const ANSWER_FILL = 'drone-card-fill';
export const ANSWER_SPOTS = 'drone-card-spots-fill';
const LIT = 'drone-card-lit';
const PLOT_ZOOM = 19.5; // a plot of a few hundred square metres, with its neighbours around it

/** The words of a plot's card, written by the server as one line ("Plot 4 · 0.08 ha · about 6,900 plants"): its name,
 * then what is known of it, each on a line of its own. */
function plotCard(label: string): HTMLElement {
  const [name, ...known] = label.split(' · ');
  const card = document.createElement('div');
  const title = document.createElement('strong');
  title.textContent = name;
  card.append(
    title,
    ...known.map((line) => {
      const said = document.createElement('p');
      said.textContent = line;
      return said;
    }),
  );
  return card;
}

/** The plots of the open answer on the land and in the list beside it, as one: the plot under the pointer is lit in
 * both, and a tap on the land or on a row opens the plot's card. */
export function useAnswerPlots(map: MLMap | null, answer: DroneCardAnswer | null) {
  const [lit, setLit] = useState<number | null>(null);
  const popup = useRef<Popup | null>(null);
  const features = answer?.overlay?.geojson.features;

  const card = useCallback(
    (at: [number, number], label: unknown) => {
      popup.current?.remove();
      if (!map || !label) return;
      popup.current = new Popup({ closeButton: false, className: 'drone-card-popup', maxWidth: '260px' })
        .setLngLat(at)
        .setDOMContent(plotCard(String(label)))
        .addTo(map);
    },
    [map],
  );

  /** Goes to a plot of the list and opens its card. */
  const open = useCallback(
    (number: number) => {
      const plot = features?.find((f) => f.properties?.number === number)?.properties;
      if (!map || typeof plot?.lon !== 'number' || typeof plot.lat !== 'number') return;
      map.flyTo({ center: [plot.lon, plot.lat], zoom: Math.max(map.getZoom(), PLOT_ZOOM), offset: panelOffset(), duration: 800 });
      card([plot.lon, plot.lat], plot.label);
    },
    [map, features, card],
  );

  // Another answer: its plots are not lit yet, and the last one's card is gone.
  // biome-ignore lint/correctness/useExhaustiveDependencies: the answer only resets them
  useEffect(() => {
    setLit(null);
    return () => {
      popup.current?.remove();
    };
  }, [answer]);

  useEffect(() => {
    if (!map) return;
    const under = (e: MapLayerMouseEvent) => {
      const number = e.features?.[0]?.properties?.number;
      map.getCanvas().style.cursor = e.features?.[0]?.properties?.label ? 'pointer' : '';
      setLit(typeof number === 'number' ? number : null);
    };
    const away = () => {
      map.getCanvas().style.cursor = '';
      setLit(null);
    };
    const tap = (e: MapLayerMouseEvent) => card([e.lngLat.lng, e.lngLat.lat], e.features?.[0]?.properties?.label);
    map.on('mousemove', ANSWER_FILL, under);
    map.on('mouseleave', ANSWER_FILL, away);
    map.on('click', ANSWER_FILL, tap);
    map.on('click', ANSWER_SPOTS, tap);
    return () => {
      map.off('mousemove', ANSWER_FILL, under);
      map.off('mouseleave', ANSWER_FILL, away);
      map.off('click', ANSWER_FILL, tap);
      map.off('click', ANSWER_SPOTS, tap);
    };
  }, [map, card]);

  useEffect(() => {
    try {
      if (!map?.getSource(ANSWER_SOURCE)) return;
      if (!map.getLayer(LIT))
        map.addLayer({ id: LIT, type: 'line', source: ANSWER_SOURCE, paint: { 'line-color': '#FFFFFF', 'line-width': 4 } });
      map.setFilter(LIT, ['==', ['get', 'number'], lit ?? -1]);
    } catch {
      /* the map's style is being replaced: the next plot lights up */
    }
  }, [map, lit]);

  return { lit, setLit, open };
}
