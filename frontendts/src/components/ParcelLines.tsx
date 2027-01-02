import type { CameraOptions, ExpressionSpecification, GeoJSONSource, MapMouseEvent, Map as MLMap } from 'maplibre-gl';
import { type ReactNode, useEffect, useMemo, useRef } from 'react';
import { TappedCard } from '@/components/FeaturePanel';
import { drawerPadding, OURS, sideways, standsAt, stripCovers } from '@/components/MapDrawer';
import { ParcelFactsList, parcelName } from '@/components/ParcelCard';
import { ParcelStrip } from '@/components/ParcelStrip';
import { WIDE_PX } from '@/components/Rail';
import { ANSWER_FILL } from '@/hooks/useAnswerPlots';
import { OWN_FIELDS, outlineFill } from '@/hooks/useOutlines';
import { PARCEL_COLOUR as FARM_LAND, type OpenParcel, PARCEL_NUMBERS_FROM, PARCELS_FROM, type ParcelsInView } from '@/hooks/useParcels';
import { useSpotlight } from '@/hooks/useSpotlight';
import { MOST_ZOOM, showOutline } from '@/lib/showOutline';
import { tappedThing } from '@/lib/tappedFeature';

// The registered parcels on the map, the smallest level of places: like the borders of the levels above they come by themselves
// where the map is close enough, and Layers takes them off. Farm land is told apart from other land; close by each parcel has its
// number and size. A tap opens a parcel's card: beside the map, or in Fields while that is open. A field on it opens its own.
// The land around the one that is open is dark, as around a field; on a phone the map also goes to it, and its lines and numbers
// are larger than on a computer: the same land is a third as wide there.

const SOURCE = 'parcels';
const NUMBERS = 'parcel-numbers';
const OPEN = 'parcel-open';
const [HIT, FARM, EDGE, LINE, OPEN_EDGE, OPEN_LINE, NUMBER] = [
  'parcels-hit',
  'parcels-farm',
  'parcels-edge',
  'parcels-line',
  'parcels-open-edge',
  'parcels-open-line',
  'parcels-number',
];
const LAYERS = [HIT, FARM, EDGE, LINE, OPEN_EDGE, OPEN_LINE, NUMBER];
const [DARK, OTHER_LAND, OPENED] = ['#14160f', '#d8d5cc', '#f0c987'];
const NOTHING: GeoJSON.FeatureCollection = { type: 'FeatureCollection', features: [] };

const onPhone = () => window.innerWidth < WIDE_PX;

type Drawn = { lines: GeoJSON.FeatureCollection; numbers: GeoJSON.FeatureCollection };

const byLand = (farm: string | number, other: string | number) => ['case', ['get', 'farm'], farm, other] as ExpressionSpecification;

function draw(map: MLMap, { lines, numbers }: Drawn, open: GeoJSON.FeatureCollection) {
  const source = map.getSource(SOURCE) as GeoJSONSource | undefined;
  if (source) {
    source.setData(lines);
    (map.getSource(NUMBERS) as GeoJSONSource).setData(numbers);
    (map.getSource(OPEN) as GeoJSONSource).setData(open);
    return;
  }
  map.addSource(SOURCE, { type: 'geojson', data: lines });
  map.addSource(NUMBERS, { type: 'geojson', data: numbers });
  map.addSource(OPEN, { type: 'geojson', data: open });
  const under = map.getLayer(outlineFill(OWN_FIELDS)) ? outlineFill(OWN_FIELDS) : undefined; // fields are drawn over parcels
  const minzoom = PARCELS_FROM;
  const more = onPhone() ? 0.6 : 0; // of a line's width
  /** A line is wider the closer the land is looked at. */
  const wide = (far: number, near: number): ExpressionSpecification => [
    'interpolate',
    ['linear'],
    ['zoom'],
    16,
    far + more,
    18.5,
    near + more,
  ];
  const add = (layer: Parameters<MLMap['addLayer']>[0]) => map.addLayer(layer, under);
  // seen by a tap, not by the eye
  add({ id: HIT, type: 'fill', source: SOURCE, minzoom, paint: { 'fill-color': FARM_LAND, 'fill-opacity': 0 } });
  // which land is farm land is asked from further off; close by the land itself is looked at, and nothing lies over it
  add({
    id: FARM,
    type: 'fill',
    source: SOURCE,
    minzoom,
    filter: ['==', ['get', 'farm'], true],
    paint: { 'fill-color': FARM_LAND, 'fill-opacity': ['interpolate', ['linear'], ['zoom'], 16, 0.14, 17.5, 0] },
  });
  add({
    id: EDGE,
    type: 'line',
    source: SOURCE,
    minzoom,
    paint: { 'line-color': DARK, 'line-width': wide(2.4, 3.4), 'line-opacity': 0.35, 'line-blur': 0.6 },
  });
  add({
    id: LINE,
    type: 'line',
    source: SOURCE,
    minzoom,
    paint: { 'line-color': byLand(FARM_LAND, OTHER_LAND), 'line-width': wide(1, 1.5), 'line-opacity': byLand(0.9, 0.65) },
  });
  add({ id: OPEN_EDGE, type: 'line', source: OPEN, paint: { 'line-color': DARK, 'line-width': 5, 'line-opacity': 0.4, 'line-blur': 1 } });
  add({ id: OPEN_LINE, type: 'line', source: OPEN, paint: { 'line-color': OPENED, 'line-width': 3 } });
  add({
    id: NUMBER,
    type: 'symbol',
    source: NUMBERS,
    minzoom: PARCEL_NUMBERS_FROM,
    layout: {
      'text-field': ['format', ['get', 'number'], {}, ['get', 'size'], { 'font-scale': 0.88 }],
      'text-font': ['Open Sans Semibold'],
      'text-size': onPhone() ? 14 : 11.5,
    },
    paint: { 'text-color': byLand(FARM_LAND, OTHER_LAND), 'text-halo-color': DARK, 'text-halo-width': 1.4 },
  });
}

function clear(map: MLMap) {
  for (const id of LAYERS) if (map.getLayer(id)) map.removeLayer(id);
  for (const id of [SOURCE, NUMBERS, OPEN]) if (map.getSource(id)) map.removeSource(id);
}

function drawnOf(parcels: OpenParcel[]): Drawn {
  return {
    lines: {
      type: 'FeatureCollection',
      features: parcels.map(({ parcel: { geometry, properties } }) => ({
        type: 'Feature',
        geometry,
        properties: { upi: properties.upi, farm: properties.farm === true },
      })),
    },
    numbers: {
      type: 'FeatureCollection',
      features: parcels.map(({ parcel: { properties } }) => ({
        type: 'Feature',
        geometry: { type: 'Point', coordinates: properties.at },
        properties: {
          number: properties.number,
          size: properties.size ? `\n${properties.size.split(' (')[0]}` : '',
          farm: properties.farm === true,
        },
      })),
    },
  };
}

const outlineOf = (open: OpenParcel | null): GeoJSON.FeatureCollection =>
  open ? { type: 'FeatureCollection', features: [open.parcel] } : NOTHING;

/** The registered parcel drawn at this point of the map, whatever lies over it. */
export function parcelAt(map: MLMap, point: MapMouseEvent['point'], parcels: readonly OpenParcel[]): OpenParcel | null {
  const upi = map.getLayer(HIT) && map.queryRenderedFeatures(point, { layers: [HIT] })[0]?.properties.upi;
  return (upi && parcels.find(({ parcel }) => parcel.properties.upi === upi)) || null;
}

/** The registered parcels on the map while `on`, and the one that is open. */
export function ParcelLines({
  map,
  seen: { parcels, close, reading, away },
  on,
  open,
  onOpen,
  drawing,
  inFields,
  card,
  sheet,
  lit,
  numbered,
  more,
  onMore,
  onZoom,
  maps,
}: {
  map: MLMap | null;
  seen: ParcelsInView;
  on: boolean;
  open: OpenParcel | null;
  onOpen: (parcel: OpenParcel | null) => void;
  /** A line is being drawn on the land: a tap is a point of it. */
  drawing: boolean;
  /** Fields is open, and shows the card. */
  inFields: boolean;
  /** A card lies over the lower half of a phone's map: this parcel's, or that of another thing. */
  card: boolean;
  /** A tool's sheet lies over the lower half of a phone's map, and this card is under it. */
  sheet: boolean;
  /** The land around the open one is dark: not while a field is picked, which has the dark around itself. */
  lit: boolean;
  /** The parcels carry their numbers and sizes. Over a farm's own photo only while Fields or a parcel is open, and not over an
   * answer, which has numbers of its own: else the farm is what is looked at. */
  numbered: boolean;
  /** On a phone: whether all that is known of the open one is shown, or its strip alone. */
  more: boolean;
  onMore: (more: boolean) => void;
  onZoom: (land: GeoJSON.Geometry) => void;
  /** The way from the open one to its own maps from the satellite (ParcelMaps). */
  maps?: ReactNode;
}) {
  const drawn = useMemo(() => drawnOf(parcels), [parcels]);
  const outline = useMemo(() => outlineOf(open), [open]);
  const shown = on || open !== null; // one that was asked for by its number is shown with the others switched off

  // which one is open is drawn below, without drawing them all again; drawn anew, it is the one that is open then
  const openNow = useRef(outline);
  openNow.current = outline;
  useEffect(() => {
    if (!map || !shown) return;
    const apply = () => draw(map, drawn, openNow.current);
    if (map.style && (map.getSource(SOURCE) || map.isStyleLoaded())) apply();
    else map.once('idle', apply);
    map.on('style.load', apply); // a new background takes them off
    return () => {
      map.off('style.load', apply);
      map.off('idle', apply);
    };
  }, [map, drawn, shown]);
  useEffect(() => {
    if (!map || !shown) return;
    return () => {
      try {
        clear(map);
      } catch {
        /* the map went first */
      }
    };
  }, [map, shown]);
  useEffect(() => {
    if (!map?.style || !shown) return; // a phone that lost its graphics has no style for a moment, and draws all of it after
    (map.getSource(OPEN) as GeoJSONSource | undefined)?.setData(outline);
  }, [map, shown, outline]);

  useEffect(() => {
    if (!map || !shown) return;
    const apply = () => map.style && map.getLayer(NUMBER) && map.setLayoutProperty(NUMBER, 'visibility', numbered ? 'visible' : 'none');
    apply();
    map.on('styledata', apply); // drawn a moment later, or again on a new background
    return () => {
      map.off('styledata', apply);
    };
  }, [map, shown, numbered]);

  useSpotlight(map, lit ? (open?.parcel.geometry ?? null) : null, OPEN_EDGE);

  // A phone shows the open one as large as the room over its strip lets it; beside a computer's map there is room for both.
  const goTo = () => {
    if (open) showOutline(map, open.parcel.geometry, open.parcel.properties.at, MOST_ZOOM, stripCovers(more));
  };
  const goToIt = useRef(goTo);
  goToIt.current = goTo;
  const goneTo = useRef<string | null>(null); // the parcel, and the room it was shown in: the map goes there once
  // Where the reader was before the first of them: closing it leads back there, unless the map was moved since, by them or by Sage.
  const cameFrom = useRef<CameraOptions | null>(null);
  const upi = open?.parcel.properties.upi;
  useEffect(() => {
    if (!map || !upi) {
      goneTo.current = null;
      cameFrom.current = null;
      return;
    }
    const room = () => `${upi} ${stripCovers(more)} ${sideways()}`;
    const go = () => {
      if (sheet || !onPhone() || goneTo.current === room()) return;
      goneTo.current = room();
      if (!map.isMoving()) cameFrom.current ??= standsAt(map);
      goToIt.current();
    };
    const size = () => `${map.getContainer().clientWidth} ${map.getContainer().clientHeight}`;
    let was = size();
    const onMove = (e: object) => {
      const turned = size() !== was; // the map says that it moves then, too
      was = size();
      if (turned || 'ours' in e) return;
      goneTo.current = room(); // somewhere else was chosen: it is not brought back when a sheet closes
      cameFrom.current = null;
    };
    go();
    map.on('movestart', onMove);
    map.on('resize', go);
    return () => {
      map.off('movestart', onMove);
      map.off('resize', go);
    };
  }, [map, upi, sheet, more]);
  const closeIt = () => {
    if (map && cameFrom.current && !sheet) {
      drawerPadding(false); // nothing lies over the map there
      map.easeTo({ ...cameFrom.current, duration: 600 }, OURS);
    }
    onOpen(null);
  };
  const closing = useRef(closeIt);
  closing.current = closeIt;

  useEffect(() => {
    if (!map || !shown || drawing) return;
    const onClick = (e: MapMouseEvent) => {
      const lands = [ANSWER_FILL, outlineFill(OWN_FIELDS)].filter((id) => map.getLayer(id));
      const taken = (lands.length && map.queryRenderedFeatures(e.point, { layers: lands }).length) || tappedThing(map, e.point, []);
      const next = taken ? null : parcelAt(map, e.point, parcels);
      if (next || taken)
        onOpen(next); // one tap opens one card
      else closing.current();
    };
    map.on('click', onClick);
    return () => {
      map.off('click', onClick);
    };
  }, [map, shown, drawing, parcels, onOpen]);

  const says = !on || !close ? null : away ? 'The land register is not answering just now' : reading ? 'Reading the land register…' : null;
  return (
    <>
      {says && (
        <p
          role="status"
          // on a phone the map's name and key are at the top: under the key's one line while a card is open, else over the question box
          className={`pointer-events-none absolute top-3 left-1/2 z-10 m-0 -translate-x-1/2 rounded-full border border-line bg-panel/90 px-3 py-1 text-[12px] whitespace-nowrap text-fg-soft shadow-md ${card ? 'max-lg:top-38' : 'max-lg:top-auto max-lg:bottom-32'}`}
        >
          {says}
        </p>
      )}
      {open && !inFields && onPhone() && (
        <ParcelStrip open={open} more={more} onMore={onMore} onZoom={goTo} onClose={closeIt} maps={maps} />
      )}
      {open && !inFields && !onPhone() && (
        <TappedCard
          label={parcelName(open)}
          heading="Registered parcel"
          onZoom={() => onZoom(open.parcel.geometry)}
          onClose={() => onOpen(null)}
        >
          <ParcelFactsList open={open} maps={maps} />
        </TappedCard>
      )}
    </>
  );
}
