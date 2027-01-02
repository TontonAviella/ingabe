import { afterEach, describe, expect, it, vi } from 'vitest';
import { FeaturePanel } from '@/components/FeaturePanel';
import { byButton, byText, click, findButton, findText, mount, unmountAll, unnamedControls } from '@/test/dom';

afterEach(unmountAll);

const nothing = vi.fn();

// Roger, 2026-11-23: the table of attributes and values under a tapped hexagon looked immature.
describe('what was tapped on the map', () => {
  it('leads a satellite hexagon with its reading and keeps the rest small under it', async () => {
    const properties = {
      plants: 'Green plants',
      ndvi: 0.52,
      weakest: 0.31,
      seen_on: '19 Nov 2026',
      older: false,
      h3_resolution: 10,
    };
    mount(<FeaturePanel layerName="Plants (NDVI) - Cyampirita" properties={properties} onZoom={nothing} onClose={nothing} />);
    // the words first, the index after them: "0.52" said nothing to whoever does not know the scale
    await findText('Green plants');
    expect(byText('NDVI 0.52')).not.toBeNull();
    expect(byText(/seen 19 Nov 2026/)).not.toBeNull();
    expect(byText('Its least green square')).not.toBeNull();
    expect(byText('about 1.5 ha')).not.toBeNull();
    // no table of attributes: the reading is not listed again, and nothing is headed "Attribute" or "Value"
    expect(document.querySelector('table')).toBeNull();
    expect(byText('NDVI (greenness, -1 to 1)')).toBeNull();
    expect(byText('Attribute')).toBeNull();
    expect(byText('Plants (NDVI) - Cyampirita')).not.toBeNull();
  });

  it('says on which parcel a square of the satellite’s map lies, and leads to it; anything else has its own card', async () => {
    const open = vi.fn();
    const square = { plants: 'Thick plants', ndvi: 0.78, seen_on: '1 Jan 2027', h3_resolution: 12 };
    const on = { name: 'Parcel 1566', open };
    mount(<FeaturePanel layerName="Plants (NDVI)" properties={square} on={on} onZoom={nothing} onClose={nothing} />);
    click(await findButton('On Parcel 1566'));
    expect(open).toHaveBeenCalledTimes(1);
    unmountAll();
    mount(<FeaturePanel layerName="Trees" properties={{ name: 'Avocado' }} on={on} onZoom={nothing} onClose={nothing} />);
    await findText('Avocado');
    expect(byButton('On Parcel 1566')).toBeNull();
  });

  it('reads soil moisture as a whole figure for its ten days', async () => {
    const properties = { moisture: 67.4, band: '65-75%', period: '1-10 Nov 2026', h3_resolution: 9, note: "FAO's first estimate" };
    mount(<FeaturePanel layerName="Soil moisture - Cyampirita" properties={properties} onZoom={nothing} onClose={nothing} />);
    await findText('67%');
    expect(byText('Soil moisture')).not.toBeNull();
    expect(byText('1-10 Nov 2026')).not.toBeNull();
    expect(byText("FAO's first estimate")).not.toBeNull();
    expect(byText('65-75%')).toBeNull(); // the blue it was once drawn in
  });

  it('reads anything else as a short list, and names its two buttons', async () => {
    const onZoom = vi.fn();
    const onClose = vi.fn();
    mount(<FeaturePanel properties={{ name: 'Plot 3', crop: 'Maize' }} onZoom={onZoom} onClose={onClose} />);
    await findText('On the map'); // the layer is no longer on the map
    expect(byText('Plot 3')).not.toBeNull();
    expect(byText('Crop')).not.toBeNull();
    click(byButton('Zoom to it') as HTMLButtonElement);
    click(byButton('Close') as HTMLButtonElement);
    expect(onZoom).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(unnamedControls()).toEqual([]);
  });

  it("shows a photo's dot the photo, when and from how high it was taken, and its file; no keys, no angles", async () => {
    const onClose = vi.fn();
    const properties = {
      sha256: 'a'.repeat(64),
      photo_key: `inspections/P1/L1/${'a'.repeat(64)}.jpg`,
      filename: 'DJI_0042.JPG',
      width: 8064,
      height: 6048,
      taken_at: '2026-11-30T16:07:50',
      lat: -1.9442949444444446,
      lon: 30.12449330555556,
      relative_altitude_m: 29.955,
      gimbal_pitch: -90,
      make: 'DJI',
    };
    mount(<FeaturePanel layerName="172 photos" properties={properties} photoUrl="/photo.jpg" onZoom={nothing} onClose={onClose} />);
    await findText('Photo');
    expect(document.querySelector('img[alt="The photo taken here"]')).not.toBeNull();
    const rows = [...document.querySelectorAll('dl > div')].map((row) => [...row.children].map((c) => c.textContent).join(': '));
    expect(rows).toEqual(['Taken: 30 Nov 2026, 16:07', 'Height: 30 m above take-off', 'File: DJI_0042.JPG']);
    expect(byButton('Next photo')).toBeNull(); // it is alone under the tap
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('several photos under one tap: says which one this is and steps to the others', async () => {
    const step = vi.fn();
    const properties = { sha256: 'a'.repeat(64), photo_key: 'k', filename: 'IMG_0001.jpeg' };
    mount(
      <FeaturePanel properties={properties} photoUrl="/photo.jpg" among={{ at: 0, count: 2, step }} onZoom={nothing} onClose={nothing} />,
    );
    await findText('Photo 1 of 2');
    click(byButton('Next photo') as HTMLButtonElement);
    click(byButton('Photo before') as HTMLButtonElement);
    expect(step.mock.calls).toEqual([[1], [-1]]);
    expect(unnamedControls()).toEqual([]);
  });
});
