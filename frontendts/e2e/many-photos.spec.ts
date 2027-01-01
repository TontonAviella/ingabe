import { expect, type Page, test } from '@playwright/test';

// 2026-12-15: 172 drone photos added together started 172 uploads at once, each on its own map version; every piece
// ran out of time and nothing was saved. Photos added together are one set, and files wait for each other.
//
// One small photo with a GPS position in Karongi (test_fixtures/drone_photos.py); bytes after the picture's end make
// each copy a photo of its own.
const PHOTO = Buffer.from(
  '/9j/4AAQSkZJRgABAQAAAQABAAD/4QDyRXhpZgAATU0AKgAAAAgABAEPAAIAAAAEREpJAAEQAAIAAAAETTNFAIdpAAQAAAABAAAAPoglAAQAAAABAAAAZAAAAAAAAZADAAIAAAAUAAAAUAAAAAAyMDI2OjEwOjA5IDE0OjAzOjIyAAAGAAEAAgAAAAJTAAAAAAIABQAAAAMAAACyAAMAAgAAAAJFAAAAAAQABQAAAAMAAADKAAUAAQAAAAEAAAAAAAYABQAAAAEAAADiAAAAAAAAAAIAAAABAAAADQAAAAEAAAqtAAAAfQAAAB0AAAABAAAAHgAAAAEAABk1AAAA+gAABwoAAAAB/9sAQwAIBgYHBgUIBwcHCQkICgwUDQwLCwwZEhMPFB0aHx4dGhwcICQuJyAiLCMcHCg3KSwwMTQ0NB8nOT04MjwuMzQy/9sAQwEJCQkMCwwYDQ0YMiEcITIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIy/8AAEQgADAAQAwEiAAIRAQMRAf/EAB8AAAEFAQEBAQEBAAAAAAAAAAABAgMEBQYHCAkKC//EALUQAAIBAwMCBAMFBQQEAAABfQECAwAEEQUSITFBBhNRYQcicRQygZGhCCNCscEVUtHwJDNicoIJChYXGBkaJSYnKCkqNDU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6g4SFhoeIiYqSk5SVlpeYmZqio6Slpqeoqaqys7S1tre4ubrCw8TFxsfIycrS09TV1tfY2drh4uPk5ebn6Onq8fLz9PX29/j5+v/EAB8BAAMBAQEBAQEBAQEAAAAAAAABAgMEBQYHCAkKC//EALURAAIBAgQEAwQHBQQEAAECdwABAgMRBAUhMQYSQVEHYXETIjKBCBRCkaGxwQkjM1LwFWJy0QoWJDThJfEXGBkaJicoKSo1Njc4OTpDREVGR0hJSlNUVVZXWFlaY2RlZmdoaWpzdHV2d3h5eoKDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uLj5OXm5+jp6vLz9PX29/j5+v/aAAwDAQACEQMRAD8Ap0UUV4Z55//Z',
  'base64',
);
const photos = (count: number, padding = 0) =>
  Array.from({ length: count }, (_, i) => ({
    name: `DJI_20261130_${String(i + 1).padStart(4, '0')}.JPG`,
    mimeType: 'image/jpeg',
    buffer: Buffer.concat([PHOTO, Buffer.from(`photo ${i}`), Buffer.alloc(padding, i)]),
  }));

async function newMap(page: Page, title: string) {
  const created = await page.request.post('/api/maps/create', { data: { title } });
  expect(created.ok()).toBe(true);
  const { id, project_id } = (await created.json()) as { id: string; project_id: string };
  await page.goto(`/project/${project_id}/${id}`);
  await page.locator('.maplibregl-canvas').waitFor({ timeout: 30_000 });
  return { id, project: project_id };
}

const layersShown = async (page: Page) => {
  const map = page.url().split('/').pop();
  const answer = await page.request.get(`/api/maps/${map}/layers`);
  return ((await answer.json()) as { layers: { name: string; feature_count?: number }[] }).layers;
};

test('172 photos become one set, through dropped pieces and a wait that is cut off', async ({ page }, testInfo) => {
  test.setTimeout(120_000);
  const { id } = await newMap(page, 'Many photos');
  const started: string[] = [];
  page.on('request', (r) => r.url().includes('upload-multipart-init') && started.push(r.url()));

  // The connection drops the first two pieces; the proxy stops waiting while the server prepares the photos.
  let pieces = 0;
  await page.route('**/upload-multipart-part?**', (route) => (++pieces <= 2 ? route.abort('connectionreset') : route.continue()));
  await page.route('**/upload-complete', async (route) => {
    await route.fetch({ timeout: 60_000 });
    await route.fulfill({ status: 524, contentType: 'text/html', body: 'A timeout occurred' });
  });

  await page.locator('input[type=file]').first().setInputFiles(photos(172, 100_000)); // 17 MB: two pieces
  await expect(page.getByText('172 photos will be added as one set')).toBeVisible();
  await expect(page.getByText(/^Adding 172 photos: \d+%$/)).toBeVisible();
  await expect(page.getByText('172 photos added')).toBeVisible({ timeout: 90_000 });
  await page.waitForURL((url) => !url.pathname.endsWith(id));

  expect(started).toHaveLength(1);
  expect(pieces).toBe(4);
  const layers = await layersShown(page);
  expect(layers.map((l) => [l.name, l.feature_count])).toEqual([['172 photos', 172]]);
  await page.screenshot({ path: testInfo.outputPath('one-set.png') });
});

test('files added together all stay on the map', async ({ page }) => {
  test.setTimeout(90_000);
  await newMap(page, 'Three files');
  const point = (name: string, lon: number) => ({
    name: `${name}.geojson`,
    mimeType: 'application/geo+json',
    buffer: Buffer.from(
      JSON.stringify({
        type: 'FeatureCollection',
        features: [{ type: 'Feature', properties: { name }, geometry: { type: 'Point', coordinates: [lon, -2] } }],
      }),
    ),
  });
  await page
    .locator('input[type=file]')
    .first()
    .setInputFiles([point('one', 30), point('two', 30.1), point('three', 30.2)]);
  await expect.poll(async () => (await layersShown(page)).map((l) => l.name).sort(), { timeout: 60_000 }).toEqual(['one', 'three', 'two']);
});
