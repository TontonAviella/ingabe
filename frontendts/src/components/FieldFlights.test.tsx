import { afterEach, describe, expect, it } from 'vitest';
import type { FieldFlight } from '@/hooks/useFieldTaps';
import { byText, findText, mount, unmountAll } from '@/test/dom';
import { FieldFlights } from './FieldFlights';

afterEach(unmountAll);

describe('one field across flights', () => {
  const flight = (day_said: string, said: string, own = false): FieldFlight => ({
    day: day_said,
    flown: !day_said.startsWith('added'),
    day_said,
    photo: `${day_said}.tif`,
    this: own,
    measured: true,
    said,
  });

  it('sets the flights side by side in the server words, this photo marked', async () => {
    mount(
      <FieldFlights
        note="No verdict."
        flights={[flight('14 March 2026', 'health index (NDVI) 0.45'), flight('2 April 2026', 'health index (NDVI) 0.71', true)]}
      />,
    );
    await findText('No verdict.');
    const lines = [...document.body.querySelectorAll('li')].map((li) => li.textContent);
    expect(lines).toEqual(['14 March 2026: health index (NDVI) 0.45', '2 April 2026 (this photo): health index (NDVI) 0.71']);
  });

  it('says nothing about a field on one flight, and asks no day: that is under the photo, in Layers', async () => {
    mount(
      <div>
        <p>card</p>
        <FieldFlights flights={[]} />
      </div>,
    );
    await findText('card');
    expect(document.body.textContent).toBe('card');
  });

  it('sends a person to Layers when photos added the same day may be other flights', async () => {
    mount(<FieldFlights flights={[]} notToldApart={2} />);
    await findText(/^2 other photos of this place were added the same day\. .*say in Layers which day each photo was flown/);
    expect(byText('This field on each flight')).toBeNull();
  });
});
