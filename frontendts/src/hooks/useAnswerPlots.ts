import { type MapLayerMouseEvent, type MapMouseEvent, type Map as MLMap, Popup } from 'maplibre-gl';
import { useCallback, useEffect, useRef, useState } from 'react';
import { panelOffset } from '@/components/CardAnswer';
import type { DroneCardAnswer } from '@/hooks/useDroneCards';
import { LAND_COLOUR } from '@/hooks/useOutlines';
import { showOutline } from '@/lib/showOutline';
import { smallThingAt } from '@/lib/tappedFeature';

/** The open answer's outlines on the map (drawn by DroneCards). */
export const ANSWER_SOURCE = 'drone-card-overlay';
export const ANSWER_FILL = 'drone-card-fill';
export const ANSWER_SPOTS = 'drone-card-spots-fill';
const LIT = 'drone-card-lit';
/** The line of the plot whose card is open. */
export const ANSWER_PICKED = 'drone-card-picked';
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
 * both, and a tap on the land or on a row opens the plot's card: on the map for an answer, in the drawer for Fields
 * (`cards`: which plot's card is open there, and what is told of a tap; a tap beside every plot picks none, and while a
 * line is being moved `onPick` is null: the plots then only lie there). */
export function useAnswerPlots(
  map: MLMap | null,
  answer: DroneCardAnswer | null,
  cards: { picked: number | null; onPick: ((number: number | null) => void) | null } | null = null,
) {
  const onPick = cards?.onPick;
  const still = onPick === null;
  const picked = cards?.picked ?? null;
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
      const land = features?.find((f) => f.properties?.number === number);
      const plot = land?.properties;
      if (!map || typeof plot?.lon !== 'number' || typeof plot.lat !== 'number') return;
      if (onPick) {
        onPick(number);
        const outline = land?.geometry;
        if (outline?.type === 'Polygon' || outline?.type === 'MultiPolygon') showOutline(map, outline, [plot.lon, plot.lat]);
        return;
      }
      map.flyTo({ center: [plot.lon, plot.lat], zoom: Math.max(map.getZoom(), PLOT_ZOOM), offset: panelOffset(), duration: 800 });
      card([plot.lon, plot.lat], plot.label);
    },
    [map, features, card, onPick],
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
    if (!map || still) return;
    const under = (e: MapLayerMouseEvent) => {
      const number = e.features?.[0]?.properties?.number;
      map.getCanvas().style.cursor = e.features?.[0]?.properties?.label ? 'pointer' : '';
      setLit(typeof number === 'number' ? number : null);
    };
    const away = () => {
      map.getCanvas().style.cursor = '';
      setLit(null);
    };
    map.on('mousemove', ANSWER_FILL, under);
    map.on('mouseleave', ANSWER_FILL, away);
    return () => {
      map.off('mousemove', ANSWER_FILL, under);
      map.off('mouseleave', ANSWER_FILL, away);
    };
  }, [map, still]);

  useEffect(() => {
    if (!map || still) return;
    if (onPick) {
      const pick = (e: MapMouseEvent) => {
        if (smallThingAt(map, e.point)) return; // a photo's dot on the plot was aimed at, not the plot
        const number = map.getLayer(ANSWER_FILL)
          ? map.queryRenderedFeatures(e.point, { layers: [ANSWER_FILL] })[0]?.properties?.number
          : null;
        onPick(typeof number === 'number' ? number : null);
      };
      map.on('click', pick);
      return () => {
        map.off('click', pick);
      };
    }
    const tap = (e: MapLayerMouseEvent) => {
      if (!smallThingAt(map, e.point)) card([e.lngLat.lng, e.lngLat.lat], e.features?.[0]?.properties?.label);
    };
    map.on('click', ANSWER_FILL, tap);
    map.on('click', ANSWER_SPOTS, tap);
    return () => {
      map.off('click', ANSWER_FILL, tap);
      map.off('click', ANSWER_SPOTS, tap);
    };
  }, [map, card, onPick, still]);

  // biome-ignore lint/correctness/useExhaustiveDependencies: another answer's plots are lit and picked afresh
  useEffect(() => {
    try {
      if (!map?.getSource(ANSWER_SOURCE)) return;
      // the open plot's line, as the reader's own open field has it, and that of the plot the pointer is on
      for (const [id, colour, number] of [
        [ANSWER_PICKED, LAND_COLOUR, picked],
        [LIT, LAND_COLOUR, lit],
      ] as const) {
        if (!map.getLayer(id)) map.addLayer({ id, type: 'line', source: ANSWER_SOURCE, paint: { 'line-color': colour, 'line-width': 4 } });
        map.setFilter(id, ['==', ['get', 'number'], number ?? -1]);
      }
    } catch {
      /* the map's style is being replaced: the next plot lights up */
    }
  }, [map, lit, picked, answer]);

  return { lit, setLit, open };
}
