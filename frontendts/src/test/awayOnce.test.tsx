import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { useOthersAsked } from '@/hooks/useAskedQuestions';
import { useDroneCardAnswer } from '@/hooks/useDroneCards';
import { useCountChecked, useFieldRecords } from '@/hooks/useFieldTaps';
import { useFieldYear } from '@/hooks/useFieldYear';
import { useHiddenLayers } from '@/hooks/useHiddenLayers';
import { useLandDay } from '@/hooks/useLandDay';
import { usePhotoBands } from '@/hooks/usePhotoBands';
import { useTowerCardAnswer } from '@/hooks/useTowers';
import { askAgain } from '@/lib/serverAway';
import type { MapLayer } from '@/lib/types';
import { mount, unmountAll } from '@/test/dom';

// One request goes astray (a phone between two masts) and the next would be answered: what was asked for comes by itself.
// Nobody should have to load the page again.
afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
  localStorage.clear();
});

const LAND: MapLayer[] = [
  { id: 'photo', name: 'Murambi', type: 'raster', bounds: [29.52, -2.03, 29.53, -2.02] },
  { id: 'L0', name: 'x', type: 'vector', metadata: { analysis_kind: 'satellite_plants', source_layer_id: 'photo' } },
];
const SQUARE: GeoJSON.Polygon = {
  type: 'Polygon',
  coordinates: [
    [
      [29, -2],
      [29.1, -2],
      [29.1, -2.1],
      [29, -2],
    ],
  ],
};
const ASKS: Record<string, () => unknown> = {
  "a question card's answer": () => useDroneCardAnswer('L1', 'c', 0),
  "a tower card's answer": () => useTowerCardAnswer('L1', 'c', 'engineer' as never),
  "a field's year": () => useFieldYear('L1', SQUARE),
  "a field's checked count": () => useCountChecked('L1', 'f'),
  "the farm's documents": () => useFieldRecords('L1'),
  'questions others asked': () => useOthersAsked('/api/layer/L1/cards'),
  "a photo's colours": () => usePhotoBands('L1', true),
  'the days of a map of the land': () => {
    const { hidden, land } = useHiddenLayers(LAND);
    return useLandDay(null, LAND, hidden, land);
  },
};
function Asks({ name }: { name: string }) {
  ASKS[name]();
  return null;
}

it.each(Object.keys(ASKS))('%s comes by itself after one lost request', async (name) => {
  let asked = 0;
  vi.stubGlobal('fetch', async () => {
    asked++;
    if (asked === 1) throw new TypeError('Failed to fetch');
    return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } });
  });
  const client = new QueryClient({ defaultOptions: { queries: { retry: askAgain, retryDelay: 5 } } });
  mount(
    <QueryClientProvider client={client}>
      <Asks name={name} />
    </QueryClientProvider>,
  );
  const states = () => [
    ...new Set(
      client
        .getQueryCache()
        .getAll()
        .map((query) => query.state.status),
    ),
  ];
  for (let tries = 0; tries < 20 && !(asked > 1 && states().includes('success')); tries++) {
    await act(async () => new Promise((done) => setTimeout(done, 25)));
  }
  const ended = states();
  client.clear();
  expect(ended).not.toContain('error');
  expect(ended).toContain('success');
});
