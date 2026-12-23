import type { Map as MLMap, RasterSourceSpecification } from 'maplibre-gl';

/**
 * Fetches the pictures of the next zoom step before anyone zooms. The map asks for a sharp picture only once it is
 * needed, and shows the blurred one until it arrives: from Rwanda each takes a trip of 0.3 to 0.7 s, and more where
 * nobody has looked before (2026-12-23). So while the map rests, the pictures one step in and one step out around the
 * pointer are fetched into the browser's own store, where the map then finds them. Only pictures whose address names
 * their version, since the browser keeps those (layer_router.py). It stops as soon as the map moves.
 */

type Box = [west: number, south: number, east: number, north: number];
type Raster = Pick<RasterSourceSpecification, 'tiles' | 'tileSize' | 'minzoom' | 'maxzoom' | 'bounds'>;

const AT_ONCE = 4; // the map's own pictures come first: MapLibre asks for up to 16 at a time
const MOST = 80; // pictures for one rest of the map (about 25 kB each)
const REST_MS = 250;

/** Is it one of our own pictures, with its version in its address? The map's style holds full addresses (MapLibreMap.tsx). */
function versioned(address = ''): boolean {
  const { origin, pathname, searchParams } = new URL(address, window.location.origin);
  return origin === window.location.origin && pathname.startsWith('/api/layer/') && /^\d+$/.test(searchParams.get('v') ?? '');
}

const across = (lng: number, z: number) => ((lng + 180) / 360) * 2 ** z;
const down = (lat: number, z: number) => ((1 - Math.asinh(Math.tan((lat * Math.PI) / 180)) / Math.PI) / 2) * 2 ** z;

/** The zoom of the pictures the map draws at `zoom`: MapLibre's own rule for a raster source. */
export const pictureZoom = (zoom: number, tileSize = 512) => Math.round(zoom + Math.log2(512 / tileSize));

/** The addresses of a raster source's pictures of zoom `z` within `box`. */
export function picturesIn(source: Raster, z: number, box: Box): string[] {
  const address = source.tiles?.[0];
  if (!address || z < (source.minzoom ?? 0) || z > (source.maxzoom ?? 22)) return [];
  const [w, s, e, n] = source.bounds ?? [-180, -85, 180, 85];
  const [west, south, east, north] = [Math.max(box[0], w), Math.max(box[1], s), Math.min(box[2], e), Math.min(box[3], n)];
  if (west >= east || south >= north) return [];
  const found: string[] = [];
  for (let y = Math.floor(down(north, z)); y <= Math.floor(down(south, z)); y++)
    for (let x = Math.floor(across(west, z)); x <= Math.floor(across(east, z)); x++)
      found.push(address.replace('{z}', `${z}`).replace('{x}', `${x}`).replace('{y}', `${y}`));
  return found;
}

/** The part of the screen that fills it after zooming by `steps` around `at`: a quarter of it one step in, four times it
 * one step out. */
function boxAfter(map: MLMap, at: { x: number; y: number }, steps: number): Box {
  const { clientWidth: width, clientHeight: height } = map.getContainer();
  const size = 2 ** -steps;
  const [left, top] = [at.x * (1 - size), at.y * (1 - size)];
  const corners = [
    map.unproject([left, top]),
    map.unproject([left + width * size, top]),
    map.unproject([left, top + height * size]),
    map.unproject([left + width * size, top + height * size]),
  ];
  const [lngs, lats] = [corners.map((c) => c.lng), corners.map((c) => c.lat)];
  return [Math.min(...lngs), Math.min(...lats), Math.max(...lngs), Math.max(...lats)];
}

/** Someone who saves data, or whose connection is slow, gets only the pictures they look at. Not on "3g": the browser says
 * that of any connection with long trips, and from Rwanda to the server they all are (0.35 to 0.6 s on 2026-12-23), which
 * is what this is for. */
function sparing(): boolean {
  const link = (navigator as { connection?: { saveData?: boolean; effectiveType?: string } }).connection;
  return !!link?.saveData || /2g/.test(link?.effectiveType ?? '');
}

export function fetchNextPictures(map: MLMap): void {
  const had = new Set<string>();
  let pointer: { x: number; y: number } | null = null;
  let resting: ReturnType<typeof setTimeout> | undefined;
  let round: AbortController | undefined;

  const wanted = (): string[] => {
    const { clientWidth, clientHeight } = map.getContainer();
    const at = pointer ?? { x: clientWidth / 2, y: clientHeight / 2 };
    const { sources, layers } = map.getStyle();
    const shown = new Set(layers.flatMap((l) => (l.type === 'raster' && l.layout?.visibility !== 'none' ? [l.source] : [])));
    const rasters = Object.entries(sources).flatMap(([id, source]) =>
      source.type === 'raster' && shown.has(id) && versioned(source.tiles?.[0]) ? [source] : [],
    );
    return [1, -1]
      .flatMap((steps) =>
        rasters.flatMap((source) => picturesIn(source, pictureZoom(map.getZoom(), source.tileSize) + steps, boxAfter(map, at, steps))),
      )
      .filter((address) => !had.has(address))
      .slice(0, MOST);
  };

  const fetchAll = async () => {
    // The map also comes to rest after a repaint that moved nothing, while a round is still on its way: one at a time,
    // or they add up and only the last can be stopped.
    if (round || document.hidden || sparing()) return;
    const left = wanted();
    const mine = new AbortController();
    round = mine;
    const { signal } = mine;
    const next = async () => {
      for (let address = left.shift(); address && !signal.aborted; address = left.shift()) {
        const reply = await fetch(address, { signal, priority: 'low' });
        await reply.blob(); // read to its end, or the browser does not keep it
        if (!reply.ok) return;
        had.add(address);
      }
    };
    // A picture that does not come is no error here: nobody waits for it, and the map asks for it itself when needed.
    await Promise.allSettled(Array.from({ length: AT_ONCE }, next));
    if (round === mine) round = undefined;
  };

  const stop = () => {
    clearTimeout(resting);
    round?.abort();
    round = undefined;
  };
  map.on('mousemove', (e) => {
    pointer = e.point;
  });
  map.on('mouseout', () => {
    pointer = null;
  });
  map.on('idle', () => {
    clearTimeout(resting);
    resting = setTimeout(fetchAll, REST_MS);
  });
  map.on('movestart', stop);
  map.on('remove', stop);
}
