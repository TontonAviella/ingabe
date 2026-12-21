import { afterEach, describe, expect, it } from 'vitest';
import type { PhotoBands } from '@/hooks/usePhotoBands';
import { byButton, byText, click, findButton, findText, mount, unmountAll } from '@/test/dom';
import { PhotoBandsForm } from './PhotoBands';

const bands = {
  band_count: 5,
  working: false,
  failed: false,
  presets: [{ label: 'Blue, green, red, red edge, near-infrared', order: ['blue', 'green', 'red', 'red_edge', 'nir'] }],
  choices: [{ id: 'other', label: 'Something else' }],
} as unknown as PhotoBands;

afterEach(unmountAll);

describe('a photo whose file does not name its bands', () => {
  it('asks a reader nothing about bands until they say the photo is theirs', async () => {
    mount(<PhotoBandsForm layerId="L1" bands={bands} />);
    await findText('This photo cannot be measured yet');
    expect(byText('Which band is which?')).toBeNull();
    expect(document.body.querySelector('input, select')).toBeNull();
    click(await findButton('I flew or processed this photo'));
    await findText('Which band is which?');
    // nothing is chosen for them, and nothing can be saved until they choose
    expect(byButton('Save the band names')?.disabled).toBe(true);
  });
});
