import { expect, test } from '@playwright/test';

// Two flaws of the live site, 2026-12-28. Every tap on a satellite's hexagon said "Part of the map did not load", on a map
// where nothing was missing, and rang the alarm for maps that do not load: a hexagon has no id to be lit by. And on a phone
// the map's whole key and the card of what was tapped hid that thing between them. With the real map, because the message
// comes from MapLibre, and with the real page, because only it has places.
//
// Uses the seeded farm of scripts/e2e_seed.py (see field-flights.spec.ts); its satellite map is put into the map's own answers here.
const PROJECT = 'PE2EFLIGHTS1';
const PLANTS = 'LE2EPLANTS01';
const NOT_LOADED = 'Part of the map did not load. Move the map to try again.';
const KEY = {
  title: 'Plants, seen 22 Dec 2026',
  name: 'Plants · NDVI',
  when: '22 Dec 2026',
  items: [],
  scene: 'plants',
  level: 1,
  levels: [
    { name: 'Thin', to: 0.5 },
    { name: 'Thick', to: 1 },
  ],
  word: 'Thick plants',
  value: '0.63',
  use: 'How much of the ground green plants cover.',
  scale: { colors: ['#7b7f4a', '#1f5b33'], low: 0, high: 0.8, low_word: 'bare', high_word: 'dense', ticks: [], mark: { at: 0.8, says: '' } },
};
// one piece of land all over the country, so that a tap beside the farm meets it
const [WEST, SOUTH, EAST, NORTH] = [28.5, -3, 31, -1];
const LAND = {
  type: 'Feature',
  properties: { ndvi: 0.63, h3_resolution: 11 },
  geometry: {
    type: 'Polygon',
    coordinates: [
      [
        [WEST, SOUTH],
        [EAST, SOUTH],
        [EAST, NORTH],
        [WEST, NORTH],
        [WEST, SOUTH],
      ],
    ],
  },
};

for (const [held, width, height] of [
  ['upright', 390, 800],
  ['upright, a small one', 360, 640],
  ['sideways', 844, 390],
] as const)
  test(`on a phone held ${held}, what is tapped is seen between its card and the key, and nothing is said to be missing`, async ({
    page,
  }) => {
    test.setTimeout(60_000);
    let mapErrors = 0;
    page.on('request', (request) => {
      if (request.url().includes('/api/client-health') && request.postData()?.includes('map_error')) mapErrors++;
    });
    await page.route(/\/api\/maps\/\w+\/style\.json/, async (route) => {
      const answer = await route.fetch();
      const style = await answer.json();
      style.sources[PLANTS] = { type: 'geojson', data: LAND };
      const paint = { 'fill-color': '#1f5b33', 'fill-opacity': 0.4 };
      style.layers.push({ id: `satellite-plants-${PLANTS}`, type: 'fill', source: PLANTS, metadata: { 'mundi:legend': KEY }, paint });
      await route.fulfill({ response: answer, json: style });
    });
    await page.route(/\/api\/maps\/\w+(\?.*)?$/, async (route) => {
      const answer = await route.fetch();
      const map = await answer.json();
      map.layers.push({ id: PLANTS, name: 'Plants', type: 'vector', metadata: {}, bounds: [WEST, SOUTH, EAST, NORTH] });
      await route.fulfill({ response: answer, json: map });
    });
    await page.setViewportSize({ width, height });
    await page.goto(`/project/${PROJECT}`);
    const key = page.getByRole('button', { name: /^Legend: Plants/ });
    await expect(key).toBeVisible({ timeout: 30_000 });
    const card = page.getByRole('region', { name: 'What you tapped' });
    // beside the farm, over the question box; the map answers a tap once it has drawn the land
    await expect(async () => {
      await page.mouse.click(width * 0.75, height - 145);
      await expect(card).toBeVisible({ timeout: 1000 });
    }).toPass({ timeout: 20_000 });

    const box = await card.boundingBox();
    const name = await page.getByRole('button', { name: 'Share' }).boundingBox();
    expect(box && name && box.y > name.y + name.height).toBe(true); // its close button is not under the map's name
    if (held === 'sideways') await expect(key).toHaveCount(0);
    else {
      const line = await key.boundingBox();
      expect(line && box && box.y - (line.y + line.height)).toBeGreaterThan(height * 0.3); // room for the thing itself
    }
    await expect(page.getByText(NOT_LOADED)).toHaveCount(0);
    expect(mapErrors).toBe(0);

    await card.getByRole('button', { name: 'Close' }).click();
    await expect(key).toBeVisible(); // the key is back
  });
