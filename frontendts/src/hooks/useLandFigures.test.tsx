import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useLandFigures } from '@/hooks/useLandFigures';
import type { MapLayer } from '@/lib/types';
import { click, findButton, mount, unmountAll } from '@/test/dom';

afterEach(unmountAll);

const photo: MapLayer = { id: 'photo', name: 'Murambi', type: 'raster', bounds: [29.52, -2.03, 29.53, -2.02] };
const land = (id: string): MapLayer => ({
  id,
  name: 'Plants',
  type: 'vector',
  metadata: { analysis_kind: 'satellite_plants', source_layer_id: 'photo' },
});

function Screen({ steps }: { steps: MapLayer[][] }) {
  const [step, setStep] = useState(0);
  useLandFigures(steps[step]);
  return (
    <button type="button" onClick={() => setStep(step + 1)}>
      step {step}
    </button>
  );
}

async function askedAgain(steps: MapLayer[][]) {
  const client = new QueryClient();
  const again = vi.spyOn(client, 'invalidateQueries');
  mount(
    <QueryClientProvider client={client}>
      <Screen steps={steps} />
    </QueryClientProvider>,
  );
  for (let i = 1; i < steps.length; i++) click(await findButton(new RegExp(`^step ${i - 1}$`)));
  await findButton(new RegExp(`^step ${steps.length - 1}$`));
  return again.mock.calls.map(([what]) => what?.queryKey);
}

describe('the figures of the fields when a map of the land comes', () => {
  it('asks for the photo’s fields and questions again', async () => {
    expect(await askedAgain([[photo], [photo, land('L1')]])).toEqual([
      ['field-taps', 'photo'],
      ['field-year', 'photo'],
      ['drone-cards', 'photo'],
      ['drone-card-answer', 'photo'],
    ]);
  });

  it('asks nothing again for a map that was there from the start, for another layer, or for one taken off', async () => {
    const points: MapLayer = { id: 'points', name: '6 photos', type: 'vector' };
    expect(
      await askedAgain([
        [photo, land('L1')],
        [photo, land('L1'), points],
        [photo, points],
      ]),
    ).toEqual([]);
  });
});
