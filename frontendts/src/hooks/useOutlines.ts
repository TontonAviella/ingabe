import type { GeoJSONSource, Map as MLMap } from 'maplibre-gl';
import { useEffect, useMemo } from 'react';

// Outlines drawn on the photo, for the reader's own fields and for a line being moved: each a line with a dark edge
// under it, the dots on it to take hold of, the taps that made it and its name. What is drawn is all in the features:
// `colour` and `width` of an outline, and `fill` where it is not lightly filled; `kind` "tap", "corner" or "label" of a point, and a label's `label` with,
// in larger letters under it, its figure (`said`) when it has one.

const EMPTY: GeoJSON.FeatureCollection = { type: 'FeatureCollection', features: [] };
const LABEL_FONT = ['Open Sans Semibold'];

/** What is being chosen or worked on: an outline offered, a line being moved, the dot of a photo. */
export const PICKED_COLOUR = '#f5a524';
/** Land: the reader's own fields, and the field or plot that is open, with the rest of the map dark (useSpotlight). */
export const LAND_COLOUR = '#ffffff';

/** The layer that takes the taps on outlines drawn under this name. */
export const outlineFill = (name: string) => `${name}-fill`;

/** The name the reader's own fields are drawn under. */
export const OWN_FIELDS = 'field-taps';

/** Keeps `data` drawn on the map under `name`; null draws nothing. */
export function useOutlines(map: MLMap | null, name: string, data: GeoJSON.FeatureCollection | null) {
  // By what the outlines are, not by which copy they came in: handing the map the same ones again draws the whole map again,
  // the screen follows the map, and that made the next copy (2026-12-22: 60 pictures a second on a map nobody touched).
  const said = JSON.stringify(data ?? EMPTY);
  const shown = useMemo<GeoJSON.FeatureCollection>(() => JSON.parse(said), [said]);
  useEffect(() => {
    if (!map) return;
    const apply = () => {
      const added = !map.getSource(name);
      if (added) {
        map.addSource(name, { type: 'geojson', data: EMPTY });
        map.addLayer({
          id: outlineFill(name),
          type: 'fill',
          source: name,
          filter: ['==', ['geometry-type'], 'Polygon'],
          paint: { 'fill-color': ['get', 'colour'], 'fill-opacity': ['coalesce', ['get', 'fill'], 0.12] },
        });
        map.addLayer({
          // a dark edge under every outline, so a pale line still shows on pale soil
          id: `${name}-casing`,
          type: 'line',
          source: name,
          filter: ['==', ['geometry-type'], 'Polygon'],
          paint: { 'line-color': '#0B0908', 'line-opacity': 0.7, 'line-width': ['+', ['get', 'width'], 3] },
        });
        map.addLayer({
          id: `${name}-line`,
          type: 'line',
          source: name,
          filter: ['==', ['geometry-type'], 'Polygon'],
          paint: { 'line-color': ['get', 'colour'], 'line-width': ['get', 'width'] },
        });
        map.addLayer({
          id: `${name}-taps`,
          type: 'circle',
          source: name,
          // the taps, and the corner dots of a line being moved (larger: they are what the reader takes hold of)
          filter: ['in', ['get', 'kind'], ['literal', ['tap', 'corner']]],
          paint: {
            'circle-radius': ['case', ['==', ['get', 'kind'], 'corner'], 8, 6],
            'circle-color': ['case', ['==', ['get', 'kind'], 'corner'], '#ffffff', ['get', 'colour']],
            'circle-stroke-color': ['case', ['==', ['get', 'kind'], 'corner'], ['get', 'colour'], '#ffffff'],
            'circle-stroke-width': ['case', ['==', ['get', 'kind'], 'corner'], 3, 2],
          },
        });
      }
      (map.getSource(name) as GeoJSONSource).setData(shown);
      if (!added) return;
      map.addLayer({
        id: `${name}-label`,
        type: 'symbol',
        source: name,
        filter: ['==', ['get', 'kind'], 'label'],
        layout: {
          'text-field': [
            'case',
            ['==', ['coalesce', ['get', 'said'], ''], ''],
            ['get', 'label'],
            ['format', ['get', 'label'], { 'font-scale': 0.85 }, '\n', {}, ['get', 'said'], { 'font-scale': 1.1 }],
          ],
          'text-font': LABEL_FONT,
          'text-size': 13,
          'text-allow-overlap': true,
        },
        // a label can have a colour of its own, where it is not a field's
        paint: { 'text-color': ['coalesce', ['get', 'colour'], '#FFF7EC'], 'text-halo-color': '#0B0908', 'text-halo-width': 1.6 },
      });
    };
    // Outlines already drawn take their new words at once: a map that still fetches pictures is not "loaded", and a field
    // went on showing the figure of one day under the date of another (the live site, 2026-12-24: up to 1.7 seconds).
    // A map whose graphics were lost has no style until the browser gives them back, and asking it for a source then throws:
    // the fields' panel stayed broken after the map had come back. 'style.load' tells of the new style.
    if (map.style && (map.getSource(name) || map.isStyleLoaded())) apply();
    else map.once('idle', apply);
    map.on('style.load', apply);
    return () => {
      map.off('style.load', apply);
      map.off('idle', apply);
    };
  }, [map, name, shown]);
  // the outlines go with whatever drew them
  useEffect(
    () => () => {
      try {
        (map?.getSource(name) as GeoJSONSource | undefined)?.setData(EMPTY);
      } catch {
        /* the map went first */
      }
    },
    [map, name],
  );
}

/** Marks the dot whose card is open as a picked field is marked: among 172 of them nobody could tell which one it was. */
export function usePickedDot(map: MLMap | null, thing: GeoJSON.Feature | null) {
  const mark = useMemo<GeoJSON.FeatureCollection | null>(
    () =>
      thing?.geometry.type.endsWith('Point')
        ? {
            type: 'FeatureCollection',
            features: [{ type: 'Feature', properties: { kind: 'tap', colour: PICKED_COLOUR }, geometry: thing.geometry }],
          }
        : null,
    [thing],
  );
  useOutlines(map, 'picked-dot', mark);
  useEffect(() => {
    if (mark && map?.getLayer('picked-dot-taps')) map.moveLayer('picked-dot-taps'); // over the line of the land it lies on
  }, [map, mark]);
}
