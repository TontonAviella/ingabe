import type { GeoJSONSource, Map as MLMap } from 'maplibre-gl';
import { useEffect, useMemo } from 'react';

type Land = GeoJSON.Polygon | GeoJSON.MultiPolygon;

const EMPTY: GeoJSON.FeatureCollection = { type: 'FeatureCollection', features: [] };
const EVERYWHERE = [
  [-180, -85],
  [180, -85],
  [180, 85],
  [-180, 85],
  [-180, -85],
];

/** Everything but one piece of land, as one shape with that land cut out of it. */
export function allBut(land: Land): GeoJSON.FeatureCollection {
  const pieces = land.type === 'Polygon' ? [land.coordinates] : land.coordinates;
  // a hole in the land (a house left out of it) is dark again
  const around: GeoJSON.Position[][][] = [
    [EVERYWHERE, ...pieces.map(([line]) => line)],
    ...pieces.flatMap(([, ...holes]) => holes.map((h) => [h])),
  ];
  return {
    type: 'FeatureCollection',
    features: [{ type: 'Feature', properties: {}, geometry: { type: 'MultiPolygon', coordinates: around } }],
  };
}

/** While a field is open the rest of the map is dark, so that its own sharp photo is what the eye meets (Roger, 2026-12-23:
 * one small field, and not only the whole map). `under`: the layer that draws the field's own line, which stays bright. */
export function useSpotlight(map: MLMap | null, land: Land | null, under: string) {
  const said = JSON.stringify(land);
  const dark = useMemo(() => {
    const open: Land | null = JSON.parse(said);
    return open ? allBut(open) : EMPTY;
  }, [said]);
  const name = `${under}-spotlight`;
  useEffect(() => {
    if (!map) return;
    const apply = () => {
      const source = map.getSource(name) as GeoJSONSource | undefined;
      if (!source && dark === EMPTY) return;
      const before = map.getLayer(under) ? under : undefined;
      if (source) {
        source.setData(dark);
        if (dark !== EMPTY) map.moveLayer(name, before);
        return;
      }
      map.addSource(name, { type: 'geojson', data: dark });
      map.addLayer(
        { id: name, type: 'fill', source: name, paint: { 'fill-color': '#0B0908', 'fill-opacity': 0.55, 'fill-antialias': false } },
        before,
      );
    };
    // not only once every picture of the map has come: it is dark for a land that is open, and light again when it closes
    if (map.style && (map.getSource(name) || map.getLayer(under) || map.isStyleLoaded())) apply();
    else map.once('idle', apply);
    map.on('style.load', apply);
    return () => {
      map.off('style.load', apply);
      map.off('idle', apply);
    };
  }, [map, name, under, dark]);
  // it is light again when whatever opened the field goes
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
