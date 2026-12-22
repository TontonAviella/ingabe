// A tile whose picture arrived cut short. The answer says 200 and the browser takes it as whole, but the picture
// cannot be opened, and MapLibre gives such a tile up: the photo keeps a hole there (the live site, 2026-12-22:
// 24,589 bytes of 35,722 came, while the map was zooming). The tile is asked for once more before it counts as broken.

import type { Map as MLMap, RasterTileSource, Tile } from 'maplibre-gl';

export interface MapErrorEvent {
  error?: { name?: string; message?: string };
  sourceId?: string;
  tile?: Tile;
}

/** true when the bytes came but are no picture, as the browsers (createImageBitmap) and MapLibre say it. */
function cannotBeOpened(error: MapErrorEvent['error']): boolean {
  return error?.name === 'InvalidStateError' || error?.name === 'EncodingError' || /^Could not load image/.test(error?.message ?? '');
}

/** For one map: a check that takes an error of the map and says whether it was a tile cut short that is now being
 * asked for again. Each tile once: if the new copy is no better, its error comes back and is told like any other. */
export function askAgainForCutTiles(map: MLMap): (event: MapErrorEvent) => boolean {
  const asked = new Set<string>();
  return ({ error, sourceId, tile }) => {
    if (!sourceId || !tile || !cannotBeOpened(error)) return false;
    const source = map.getSource<RasterTileSource>(sourceId);
    const id = `${sourceId} ${tile.tileID.key}`;
    if (source?.type !== 'raster' || asked.has(id)) return false;
    asked.add(id);
    void askAgain(map, source, tile);
    return true;
  };
}

async function askAgain(map: MLMap, source: RasterTileSource, tile: Tile): Promise<void> {
  const address = tile.tileID.canonical.url(source.tiles, map.getPixelRatio(), source.scheme);
  try {
    // 'reload' passes over the cut copy the browser may keep, and puts the new one in its place
    await (await fetch(address, { cache: 'reload' })).arrayBuffer();
  } catch {
    // no answer this time: the map's own request, next, meets the same and says so
  }
  const tiles = map.style?.tileManagers[source.id];
  if (tiles?.getTileByID(tile.tileID.key) !== tile) return; // the map has moved on
  // Not map.refreshTiles: it marks the tile as one that can be drawn, and drawing one with no picture yet throws.
  await tiles._reloadTile(tile.tileID.key, 'loading');
}
