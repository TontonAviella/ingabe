import { expect, type Page, test } from '@playwright/test';

// A photo tile that arrived cut short left a hole in the photo until the page was opened again, and rang the
// "maps may not load for people" alarm (the live site, 2026-12-22). It is asked for once more. With the real map,
// because the repair reaches into MapLibre: an upgrade that moves that part fails here.
//
// Uses the seeded farm of scripts/e2e_seed.py (see field-flights.spec.ts).
const PROJECT = 'PE2EFLIGHTS1';
const APRIL = 'LE2EAPRIL001';
const TILE = new RegExp(`/api/layer/${APRIL}/\\d+/\\d+/\\d+\\.webp`);
const NOT_LOADED = 'Part of the map did not load. Move the map to try again.';

/** Opens the farm with one photo tile cut short, the first `cuts` times it is asked for. Says how often it was asked
 * for, how often it was sent whole, and which errors the page and the map reported. */
async function openWithACutTile(page: Page, cuts: number) {
  const seen = { asked: 0, whole: 0, pageErrors: [] as string[], mapErrors: 0 };
  let cut: string | undefined;
  page.on('pageerror', (error) => seen.pageErrors.push(error.message));
  page.on('request', (request) => {
    if (request.url().includes('/api/client-health') && request.postData()?.includes('map_error')) seen.mapErrors++;
  });
  await page.route(TILE, async (route) => {
    const path = new URL(route.request().url()).pathname;
    cut ??= path;
    if (path !== cut) return route.continue();
    const answer = await route.fetch();
    const body = await answer.body();
    const { 'content-length': _, ...headers } = answer.headers();
    seen.asked++;
    if (seen.asked <= cuts) return route.fulfill({ status: 200, headers, body: body.subarray(0, Math.floor(body.length / 2)) });
    seen.whole++;
    return route.fulfill({ status: 200, headers, body });
  });
  await page.goto(`/project/${PROJECT}`);
  await page.locator('.maplibregl-canvas').waitFor({ timeout: 30_000 });
  await expect.poll(() => seen.asked, { timeout: 30_000 }).toBeGreaterThan(1);
  return seen;
}

test('a photo tile cut short is asked for again, and nobody is told', async ({ page }) => {
  test.setTimeout(90_000);
  const seen = await openWithACutTile(page, 1);
  await page.waitForTimeout(2000);
  expect(seen.whole).toBe(2); // once into the browser's store, once for the map
  expect(seen.mapErrors).toBe(0);
  await expect(page.getByText(NOT_LOADED)).toHaveCount(0);
  expect(seen.pageErrors).toEqual([]); // the map went on drawing meanwhile
});

test('a photo tile that stays cut is said once, and counted', async ({ page }) => {
  test.setTimeout(90_000);
  const seen = await openWithACutTile(page, Number.POSITIVE_INFINITY);
  await expect(page.getByText(NOT_LOADED)).toHaveCount(1, { timeout: 15_000 });
  expect(seen.mapErrors).toBe(1);
  expect(seen.pageErrors).toEqual([]);
});
