// Which drawn layers belong to a layer the person has hidden.
//
// A hidden layer came back on the map in two ways (the live site, 2026-11-19): the hide was dropped when the
// map was still loading tiles, and every fresh style from the server drew all layers again. So the hidden list
// is applied in two places with the same rule: on the map as it is, and on a style before it is given to the map.
//
// A third way was found on 2027-01-02: the style comes in one answer of the server and the list of layers in another. When the list
// was late, the satellite's maps of one parcel lay over each other, with a key for each.

interface StyleLayerLike {
  type?: string;
  source?: unknown;
  layout?: Record<string, unknown>;
}

/** The layers that are not drawn; null while the map's list of layers is not here yet and nobody can say. */
export type Hidden = readonly string[] | null;

/** A layer of the map itself, by its id, and not of the background. */
const OWN = /^L[A-Za-z0-9]{11}$/;

/** Whether this drawn layer belongs to a hidden one. A source is the layer's id, or the id after a prefix ("raster-source-{id}",
 * "cog-source-{id}", "worldcover-source-{id}"). While the list is not here only the map's pictures (a drone map) are drawn. */
export function isHidden({ type, source }: StyleLayerLike, hidden: Hidden): boolean {
  if (typeof source !== 'string') return false;
  if (!hidden) return type !== 'raster' && OWN.test(source);
  return hidden.some((id) => source === id || source.endsWith(`-${id}`));
}

/** Marks the hidden layers' drawn layers as not shown, in a style about to be given to the map. Changes the
 * style it is given (pass a copy). */
export function hideInStyle(style: { layers?: StyleLayerLike[] }, hidden: Hidden): void {
  for (const layer of style.layers ?? []) {
    if (isHidden(layer, hidden)) layer.layout = { ...(layer.layout ?? {}), visibility: 'none' };
  }
}
