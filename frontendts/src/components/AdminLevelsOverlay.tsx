import type { GeoJSONSource, MapGeoJSONFeature, MapMouseEvent, Map as MLMap } from 'maplibre-gl';
import { useEffect, useState } from 'react';
import { AdminUnitTooltip } from '@/components/AdminUnitTooltip';
import { MapPlace } from '@/components/MapPlace';
import { type AdminLevel, useAdminOutlines, useDistrictNdviMap } from '@/hooks/useRwandaApi';
import { levelForZoom, viewBbox } from '@/lib/adminLevels';
import type { Box } from '@/lib/openingView';

// Rwanda's admin outlines on the project map: districts, then sectors, cells
// and villages as you zoom in. Outlines only (no fill), so the user's own
// layers stay visible. The place in the middle of the map is named whether the
// lines show or not; with them, hovering names any other unit, and a district with
// its latest NDVI. Over a farm photo the pointer names nothing: there it is on the crops.

const DISTRICT_SRC = 'rw-admin-districts';
const UNIT_SRC = 'rw-admin-units';
const LAYERS = {
  districtHit: 'rw-admin-district-hit',
  districtLine: 'rw-admin-district-line',
  unitHit: 'rw-admin-unit-hit',
  unitCasing: 'rw-admin-unit-casing',
  unitLine: 'rw-admin-unit-line',
  districtCasing: 'rw-admin-district-casing',
  unitHover: 'rw-admin-unit-hover',
};
const LINES = [LAYERS.unitCasing, LAYERS.unitLine, LAYERS.districtCasing, LAYERS.districtLine, LAYERS.unitHover];
const EMPTY: GeoJSON.FeatureCollection = { type: 'FeatureCollection', features: [] };

/** Adds the sources and layers if a style reload removed them. */
function ensureLayers(map: MLMap) {
  if (!map.getSource(DISTRICT_SRC)) map.addSource(DISTRICT_SRC, { type: 'geojson', data: EMPTY });
  if (!map.getSource(UNIT_SRC)) map.addSource(UNIT_SRC, { type: 'geojson', data: EMPTY });
  const add = (spec: Parameters<MLMap['addLayer']>[0]) => {
    if (!map.getLayer(spec.id)) map.addLayer(spec);
  };
  // Transparent fills only exist so hover can find the unit under the cursor.
  add({ id: LAYERS.districtHit, type: 'fill', source: DISTRICT_SRC, paint: { 'fill-color': '#000', 'fill-opacity': 0 } });
  add({ id: LAYERS.unitHit, type: 'fill', source: UNIT_SRC, paint: { 'fill-color': '#000', 'fill-opacity': 0 } });
  // Dark casings keep the outlines readable on light basemaps too.
  add({
    id: LAYERS.unitCasing,
    type: 'line',
    source: UNIT_SRC,
    paint: { 'line-color': '#111827', 'line-width': 2.2, 'line-opacity': 0.45 },
  });
  add({ id: LAYERS.unitLine, type: 'line', source: UNIT_SRC, paint: { 'line-color': '#ffffff', 'line-width': 0.8, 'line-opacity': 0.8 } });
  add({
    id: LAYERS.districtCasing,
    type: 'line',
    source: DISTRICT_SRC,
    paint: { 'line-color': '#111827', 'line-width': 3.4, 'line-opacity': 0.55 },
  });
  add({
    id: LAYERS.districtLine,
    type: 'line',
    source: DISTRICT_SRC,
    paint: { 'line-color': '#facc15', 'line-width': 1.6, 'line-opacity': 0.9 },
  });
  add({
    id: LAYERS.unitHover,
    type: 'line',
    source: UNIT_SRC,
    filter: ['==', ['get', 'id'], ''],
    paint: { 'line-color': '#facc15', 'line-width': 2.5 },
  });
}

const inside = (boxes: readonly Box[], { lng, lat }: { lng: number; lat: number }) =>
  boxes.some(([west, south, east, north]) => lng >= west && lng <= east && lat >= south && lat <= north);

/** The names from the district down to the unit under a point of the map. */
function placeNames(district: Record<string, unknown> | undefined, unit: Record<string, unknown> | undefined): string[] {
  return [district?.district, unit?.sector, unit?.cell, unit?.name].filter(
    (name): name is string => typeof name === 'string' && name !== '',
  );
}

const NO_PHOTOS: readonly Box[] = [];

export function AdminLevelsOverlay({
  map,
  projectId,
  photos = NO_PHOTOS,
  quiet = false,
  lines,
  onPlace,
}: {
  map: MLMap | null;
  projectId?: string;
  /** Whether the borders are drawn (Layers). */
  lines: boolean;
  /** Told the names of the place in the middle of the map; without it, they are shown at the top of the map. */
  onPlace?: (names: string[]) => void;
  /** Where the map's farm photos lie. */
  photos?: readonly Box[];
  /** No hover card: another tool is using the pointer (tapping a field), or on a phone, where a tap brings it up, what was
   * tapped has opened a card of its own. */
  quiet?: boolean;
}) {
  const [view, setView] = useState<{ level: AdminLevel; bbox: string | null }>({ level: 'district', bbox: null });
  const [hover, setHover] = useState<{ district: MapGeoJSONFeature; unit?: MapGeoJSONFeature; x: number; y: number } | null>(null);
  const { data: districts } = useDistrictNdviMap(projectId);
  const outlines = useAdminOutlines(view.level, view.bbox);
  const [place, setPlace] = useState<string[]>([]);
  const units = view.level !== 'district' && outlines.data?.level === view.level ? outlines.data : null;

  // Level and view follow the camera.
  useEffect(() => {
    if (!map) return;
    const onMove = () => {
      const level = levelForZoom(map.getZoom());
      setView({ level, bbox: level === 'district' ? null : viewBbox(map) });
    };
    onMove();
    map.on('moveend', onMove);
    return () => {
      map.off('moveend', onMove);
    };
  }, [map]);

  // Layers: added now and again after every style reload (Sage and the
  // basemap switcher call setStyle, which drops layers added directly).
  useEffect(() => {
    if (!map) return;
    // isStyleLoaded() is false while tiles load, so try now and retry once the
    // map is idle if the style itself is not ready yet.
    const apply = () => {
      try {
        ensureLayers(map);
        for (const id of LINES) map.setLayoutProperty(id, 'visibility', lines ? 'visible' : 'none');
      } catch {
        map.once('idle', apply);
        return;
      }
      (map.getSource(DISTRICT_SRC) as GeoJSONSource).setData((districts as unknown as GeoJSON.FeatureCollection) ?? EMPTY);
      (map.getSource(UNIT_SRC) as GeoJSONSource).setData((units as unknown as GeoJSON.FeatureCollection) ?? EMPTY);
    };
    apply();
    map.on('style.load', apply);
    return () => {
      map.off('style.load', apply);
      map.off('idle', apply);
    };
  }, [map, lines, districts, units]);

  // The place in the middle of the map, once it has come to rest.
  useEffect(() => {
    if (!map) return;
    const read = () => {
      if (!map.getLayer(LAYERS.districtHit) || !map.getLayer(LAYERS.unitHit)) return;
      const middle = map.project(map.getCenter());
      const under = (layer: string) => map.queryRenderedFeatures(middle, { layers: [layer] })[0]?.properties;
      const names = placeNames(under(LAYERS.districtHit), under(LAYERS.unitHit));
      setPlace((shown) => (shown.join() === names.join() ? shown : names));
    };
    map.on('idle', read);
    return () => {
      map.off('idle', read);
    };
  }, [map]);
  useEffect(() => onPlace?.(place), [place, onPlace]);

  // Hover card.
  useEffect(() => {
    if (!map || !lines || quiet) return;
    const onMouseMove = (e: MapMouseEvent) => {
      if (!map.getLayer(LAYERS.districtHit)) return;
      if (inside(photos, e.lngLat)) {
        if (map.getLayer(LAYERS.unitHover)) map.setFilter(LAYERS.unitHover, ['==', ['get', 'id'], '']);
        setHover(null);
        return;
      }
      const district = map.queryRenderedFeatures(e.point, { layers: [LAYERS.districtHit] })[0];
      const unit = map.getLayer(LAYERS.unitHit) ? map.queryRenderedFeatures(e.point, { layers: [LAYERS.unitHit] })[0] : undefined;
      if (map.getLayer(LAYERS.unitHover)) map.setFilter(LAYERS.unitHover, ['==', ['get', 'id'], unit?.properties?.id ?? '']);
      setHover(district ? { district, unit, x: e.point.x, y: e.point.y } : null);
    };
    const onLeave = () => setHover(null);
    map.on('mousemove', onMouseMove);
    map.getCanvas().addEventListener('mouseleave', onLeave);
    return () => {
      map.off('mousemove', onMouseMove);
      map.getCanvas().removeEventListener('mouseleave', onLeave);
      // one that makes way does not come back at its old place: the pointer, or the finger, is somewhere else by then
      if (map.style && map.getLayer(LAYERS.unitHover)) map.setFilter(LAYERS.unitHover, ['==', ['get', 'id'], '']);
      setHover(null);
    };
  }, [map, lines, photos, quiet]);

  if (!districts) return null;
  return (
    <>
      <div
        className={`pointer-events-none absolute top-3 left-1/2 z-10 flex -translate-x-1/2 flex-col items-center gap-1 ${onPlace ? 'max-lg:top-20' : ''}`}
      >
        {!onPlace && <MapPlace names={place} className="rounded-full border border-line bg-panel/90 px-3.5 py-1.5 shadow-md" />}
        {lines && units?.truncated && (
          <p className="m-0 rounded-full border border-line bg-panel/90 px-3 py-1 text-[12px] text-fg-soft shadow-md">
            Zoom in to see every {view.level}
          </p>
        )}
      </div>
      {hover && !quiet && (
        <AdminUnitTooltip
          district={hover.district.properties}
          unit={hover.unit?.properties}
          x={hover.x}
          y={hover.y}
          vegetation={districts?.vegetation !== false}
        />
      )}
    </>
  );
}
