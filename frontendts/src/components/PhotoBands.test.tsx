import { apiFetch } from '@mundi/ee';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PhotoBands } from '@/hooks/usePhotoBands';
import { MayEdit } from '@/lib/mayEdit';
import { byButton, byText, click, findButton, findBy, findText, mount, unmountAll } from '@/test/dom';
import { PhotoBandsForm } from './PhotoBands';

const bands = {
  band_count: 5,
  working: false,
  failed: false,
  presets: [{ label: 'Blue, green, red, red edge, near-infrared', order: ['blue', 'green', 'red', 'red_edge', 'nir'] }],
  choices: [{ id: 'other', label: 'Something else' }],
} as unknown as PhotoBands;

vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));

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

  it('takes the order they pick, or one band at a time, and sends the unit of heat only with a thermal band', async () => {
    const ask = vi.mocked(apiFetch);
    ask.mockImplementation(async () => new Response(JSON.stringify({ detail: 'Two bands cannot both be red.' }), { status: 422 }));
    const choices = ['other', 'red', 'nir', 'thermal'].map((id) => ({ id, label: id === 'other' ? 'Something else' : `The ${id} band` }));
    const presets = [{ label: 'Red first', order: ['red', 'nir', 'other'] }];
    mount(
      <MayEdit.Provider value>
        <PhotoBandsForm layerId="L1" bands={{ ...bands, band_count: 3, presets, choices }} />
      </MayEdit.Provider>,
    );
    const sent = () => JSON.parse(String(ask.mock.calls.at(-1)?.[1]?.body));
    const order = (name: string) => findBy(() => byText(name, 'label')?.querySelector('input') ?? null, name);
    const pick = (select: HTMLSelectElement, value: string) => {
      Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')?.set?.call(select, value);
      select.dispatchEvent(new Event('change', { bubbles: true }));
    };
    const lists = () => [...document.querySelectorAll('select')];

    click(await findButton('I flew or processed this photo'));
    click(await order('Red first'));
    await vi.waitFor(() => expect(byButton('Save the band names')?.disabled).toBe(false));
    click(await findButton('Save the band names'));
    await findText('Two bands cannot both be red.');
    expect(sent()).toEqual({ order: ['red', 'nir', 'other'], thermal_unit: null });

    click(await order('Another order')); // starts from the one picked
    await vi.waitFor(() => expect(lists().map((list) => list.value)).toEqual(['red', 'nir', 'other']));
    pick(lists()[2], 'thermal');
    await findText('The thermal band is in');
    pick(lists()[3], 'celsius');
    await vi.waitFor(() => expect(lists()[3].value).toBe('celsius'));
    click(await findButton('Save the band names'));
    await vi.waitFor(() => expect(sent()).toEqual({ order: ['red', 'nir', 'thermal'], thermal_unit: 'celsius' }));
    pick(lists()[2], 'other'); // no heat after all: its unit is not sent
    await vi.waitFor(() => expect(lists()).toHaveLength(3));
    click(await findButton('Save the band names'));
    await vi.waitFor(() => expect(sent()).toEqual({ order: ['red', 'nir', 'other'], thermal_unit: null }));
  });
});
