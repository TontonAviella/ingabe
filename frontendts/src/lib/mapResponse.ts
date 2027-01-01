import { refusedWithoutWords } from './mapLoadError';
import { nobodyAnswered } from './serverAway';
import { ServerError } from './serverError';
import type { MapData, MapLayer } from './types';

function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

/** A layer as the map can draw it: without edges or details that are not ones, and null when it is no layer at all. One layer
 *  saved without its edges closed the whole map for everybody, for good (2027-01-01). */
function readableLayer(value: unknown): MapLayer | null {
  if (!isRecord(value)) return null;
  if (typeof value.id !== 'string' || typeof value.name !== 'string' || typeof value.type !== 'string') return null;
  const { bounds, metadata, ...layer } = value;
  const edges = Array.isArray(bounds) && bounds.length > 0 && bounds.every((item) => typeof item === 'number' && Number.isFinite(item));
  return { ...layer, ...(edges && { bounds }), ...(isRecord(metadata) && { metadata }) } as unknown as MapLayer;
}

function isChangelogEntry(value: unknown): boolean {
  return (
    isRecord(value) &&
    typeof value.message === 'string' &&
    typeof value.map_state === 'string' &&
    (typeof value.last_edited === 'string' || value.last_edited === null)
  );
}

export async function parseMapResponse(response: Response): Promise<MapData> {
  if (response.status === 404) {
    throw new Error('Map not found');
  }
  if (!response.ok) {
    const away = nobodyAnswered(response.status, response.headers.get('content-type'));
    throw new ServerError(response.status, refusedWithoutWords(response.status), away);
  }

  const payload: unknown = await response.json();
  if (
    !isRecord(payload) ||
    typeof payload.map_id !== 'string' ||
    typeof payload.project_id !== 'string' ||
    !Array.isArray(payload.layers) ||
    !Array.isArray(payload.changelog) ||
    !payload.changelog.every(isChangelogEntry)
  ) {
    throw new Error('Map response has an invalid shape');
  }
  const layers = payload.layers.map(readableLayer).filter((layer) => layer !== null);
  return { ...payload, layers } as unknown as MapData;
}
