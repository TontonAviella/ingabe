import { expect, type Page, test } from '@playwright/test';

// Two photos of one plant, taken with a phone 21 seconds apart (test_fixtures/drone_photos.py). The phone was not sure of
// its place for the first ("within 3,781 m") and put it 3.8 km from the farm; for the second it was ("within 6 m").
const FIRST =
  '/9j/4AAQSkZJRgABAQAAAQABAAD/4QEKRXhpZgAATU0AKgAAAAgABAEPAAIAAAAGAAAAPgEQAAIAAAAKAAAARIdpAAQAAAABAAAAToglAAQAAAABAAAAiAAAAABBcHBsZQBpUGhvbmUgMTQAAAKQAwACAAAAFAAAAGyQEQACAAAABwAAAIAAAAAAMjAyNjoxMDowOSAwOTozMDoyMgArMDI6MDAAAAAFAAEAAgAAAAJTAAAAAAIABQAAAAMAAADKAAMAAgAAAAJFAAAAAAQABQAAAAMAAADiAB8ADAAAAAEAAAD6AAAAAAAAAAEAAAABAAAANgAAAAEAAAONAAAAGQAAAB4AAAABAAAAAwAAAAEAAAQvAAAAGUCtiwAAAAAA/9sAQwAIBgYHBgUIBwcHCQkICgwUDQwLCwwZEhMPFB0aHx4dGhwcICQuJyAiLCMcHCg3KSwwMTQ0NB8nOT04MjwuMzQy/9sAQwEJCQkMCwwYDQ0YMiEcITIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIy/8AAEQgADAAQAwEiAAIRAQMRAf/EAB8AAAEFAQEBAQEBAAAAAAAAAAABAgMEBQYHCAkKC//EALUQAAIBAwMCBAMFBQQEAAABfQECAwAEEQUSITFBBhNRYQcicRQygZGhCCNCscEVUtHwJDNicoIJChYXGBkaJSYnKCkqNDU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6g4SFhoeIiYqSk5SVlpeYmZqio6Slpqeoqaqys7S1tre4ubrCw8TFxsfIycrS09TV1tfY2drh4uPk5ebn6Onq8fLz9PX29/j5+v/EAB8BAAMBAQEBAQEBAQEAAAAAAAABAgMEBQYHCAkKC//EALURAAIBAgQEAwQHBQQEAAECdwABAgMRBAUhMQYSQVEHYXETIjKBCBRCkaGxwQkjM1LwFWJy0QoWJDThJfEXGBkaJicoKSo1Njc4OTpDREVGR0hJSlNUVVZXWFlaY2RlZmdoaWpzdHV2d3h5eoKDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uLj5OXm5+jp6vLz9PX29/j5+v/aAAwDAQACEQMRAD8Ap0UUV4Z55//Z';
const SECOND =
  '/9j/4AAQSkZJRgABAQAAAQABAAD/4QEKRXhpZgAATU0AKgAAAAgABAEPAAIAAAAGAAAAPgEQAAIAAAAKAAAARIdpAAQAAAABAAAAToglAAQAAAABAAAAiAAAAABBcHBsZQBpUGhvbmUgMTQAAAKQAwACAAAAFAAAAGyQEQACAAAABwAAAIAAAAAAMjAyNjoxMDowOSAwOTozMDo0MwArMDI6MDAAAAAFAAEAAgAAAAJTAAAAAAIABQAAAAMAAADKAAMAAgAAAAJFAAAAAAQABQAAAAMAAADiAB8ADAAAAAEAAAD6AAAAAAAAAAEAAAABAAAAOAAAAAEAAAPJAAAAGQAAAB4AAAABAAAAAwAAAAEAAAQvAAAAGUAXMzMzMzMz/9sAQwAIBgYHBgUIBwcHCQkICgwUDQwLCwwZEhMPFB0aHx4dGhwcICQuJyAiLCMcHCg3KSwwMTQ0NB8nOT04MjwuMzQy/9sAQwEJCQkMCwwYDQ0YMiEcITIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIy/8AAEQgADAAQAwEiAAIRAQMRAf/EAB8AAAEFAQEBAQEBAAAAAAAAAAABAgMEBQYHCAkKC//EALUQAAIBAwMCBAMFBQQEAAABfQECAwAEEQUSITFBBhNRYQcicRQygZGhCCNCscEVUtHwJDNicoIJChYXGBkaJSYnKCkqNDU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6g4SFhoeIiYqSk5SVlpeYmZqio6Slpqeoqaqys7S1tre4ubrCw8TFxsfIycrS09TV1tfY2drh4uPk5ebn6Onq8fLz9PX29/j5+v/EAB8BAAMBAQEBAQEBAQEAAAAAAAABAgMEBQYHCAkKC//EALURAAIBAgQEAwQHBQQEAAECdwABAgMRBAUhMQYSQVEHYXETIjKBCBRCkaGxwQkjM1LwFWJy0QoWJDThJfEXGBkaJicoKSo1Njc4OTpDREVGR0hJSlNUVVZXWFlaY2RlZmdoaWpzdHV2d3h5eoKDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uLj5OXm5+jp6vLz9PX29/j5+v/aAAwDAQACEQMRAD8Ap0UUV4Z55//Z';
// The first as a phone's browser hands it over when it is taken in a page: its place is left out.
const PLACELESS =
  '/9j/4AAQSkZJRgABAQAAAQABAAD/4QCERXhpZgAATU0AKgAAAAgAAwEPAAIAAAAGAAAAMgEQAAIAAAAKAAAAOIdpAAQAAAABAAAAQgAAAABBcHBsZQBpUGhvbmUgMTQAAAKQAwACAAAAFAAAAGCQEQACAAAABwAAAHQAAAAAMjAyNjoxMDowOSAwOTozMDoyMgArMDI6MDAAAP/bAEMACAYGBwYFCAcHBwkJCAoMFA0MCwsMGRITDxQdGh8eHRocHCAkLicgIiwjHBwoNyksMDE0NDQfJzk9ODI8LjM0Mv/bAEMBCQkJDAsMGA0NGDIhHCEyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMv/AABEIAAwAEAMBIgACEQEDEQH/xAAfAAABBQEBAQEBAQAAAAAAAAAAAQIDBAUGBwgJCgv/xAC1EAACAQMDAgQDBQUEBAAAAX0BAgMABBEFEiExQQYTUWEHInEUMoGRoQgjQrHBFVLR8CQzYnKCCQoWFxgZGiUmJygpKjQ1Njc4OTpDREVGR0hJSlNUVVZXWFlaY2RlZmdoaWpzdHV2d3h5eoOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4eLj5OXm5+jp6vHy8/T19vf4+fr/xAAfAQADAQEBAQEBAQEBAAAAAAAAAQIDBAUGBwgJCgv/xAC1EQACAQIEBAMEBwUEBAABAncAAQIDEQQFITEGEkFRB2FxEyIygQgUQpGhscEJIzNS8BVictEKFiQ04SXxFxgZGiYnKCkqNTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqCg4SFhoeIiYqSk5SVlpeYmZqio6Slpqeoqaqys7S1tre4ubrCw8TFxsfIycrS09TV1tfY2dri4+Tl5ufo6ery8/T19vf4+fr/2gAMAwEAAhEDEQA/AKdFFFeGeef/2Q==';
const photo = (name: string, data: string) => ({ name, mimeType: 'image/jpeg', buffer: Buffer.from(data, 'base64') });

async function added(page: Page, photos: ReturnType<typeof photo>[], said: string) {
  const created = await page.request.post('/api/maps/create', { data: { title: 'Phone photos' } });
  const { id, project_id } = (await created.json()) as { id: string; project_id: string };
  await page.goto(`/project/${project_id}/${id}`);
  await page.locator('.maplibregl-canvas').first().waitFor({ timeout: 30_000 });
  await page.locator('input[type=file]').first().setInputFiles(photos);
  await expect(page.getByText(said).first()).toBeVisible({ timeout: 45_000 });
  // the map goes to where they were taken: their dot is in the middle of it, and a tap opens the photo
  const card = page.getByLabel('What you tapped');
  let up = 0; // the middle of the part no panel covers lies a little above the middle of the map
  await expect(async () => {
    const box = await page.locator('.maplibregl-canvas').first().boundingBox();
    if (box) await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2 - up);
    up = (up + 6) % 60;
    await expect(card).toBeVisible({ timeout: 700 });
  }).toPass({ timeout: 40_000, intervals: [100] });
  return card;
}

test('photos of one plant stand together, and each can be opened', async ({ page }) => {
  test.setTimeout(120_000);
  const card = await added(page, [photo('IMG_0001.jpeg', FIRST), photo('IMG_0002.jpeg', SECOND)], '2 photos added');
  await expect(card).toContainText(/Photo [12] of 2/);
  if (await card.getByText('Photo 2 of 2').count()) await card.getByLabel('Photo before').click();
  await expect(card).toContainText('Photo 1 of 2');
  await expect(card).toContainText('As IMG_0002.jpeg, taken moments apart: the phone was not yet sure');
  await card.getByLabel('Next photo').click();
  await expect(card).toContainText('Photo 2 of 2');
  await expect(card).toContainText('IMG_0002.jpeg');
  await expect(card.getByText('Place')).toHaveCount(0); // the phone was sure: the dot says it all
  await expect.poll(() => card.locator('img').evaluate((img: HTMLImageElement) => img.naturalWidth)).toBe(16);
});

test('one photo alone has a dot where it was taken', async ({ page }) => {
  test.setTimeout(120_000);
  const card = await added(page, [photo('IMG_0001.jpeg', FIRST)], 'IMG_0001');
  await expect(card).toContainText('May be 3.8 km off: the phone was not sure');
  await expect(card.getByLabel('Next photo')).toHaveCount(0);
});

test('a photo taken in Ingabe stands where the phone is', async ({ browser }) => {
  test.setTimeout(120_000);
  // a phone's browser: a finger for a pointer, a place it may tell, and a photo with its place taken out
  const phone = await browser.newContext({
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    isMobile: true,
    geolocation: { latitude: -1.9441, longitude: 30.0619, accuracy: 6 },
    permissions: ['geolocation'],
  });
  const page = await phone.newPage();
  const created = await page.request.post('/api/maps/create', { data: { title: 'Taken here' } });
  const { id, project_id } = (await created.json()) as { id: string; project_id: string };
  await page.goto(`/project/${project_id}/${id}`);
  await page.locator('.maplibregl-canvas').first().waitFor({ timeout: 30_000 });
  const add = page.locator('[data-tool="layers"]').getByRole('button', { name: 'Add a photo or file' });
  if (!(await add.isVisible())) await page.getByRole('navigation', { name: 'Map tools' }).getByRole('button', { name: 'Layers' }).tap();
  await add.tap();
  await page.getByRole('menuitem', { name: /Take a photo/ }).tap();
  await expect(page.getByText('Ingabe knows where you are, to within 6 m.')).toBeVisible();
  await page.locator('input[capture]').setInputFiles(photo('image.jpg', PLACELESS));
  const uploaded = page.waitForResponse((r) => r.url().includes('/upload-complete'));
  await page.getByRole('button', { name: 'Add this photo' }).tap();
  const layer = (await (await uploaded).json()) as { id: string };
  const points = (await (await page.request.get(`/api/layer/${layer.id}.geojson`)).json()) as {
    features: { geometry: { coordinates: number[] }; properties: { filename: string } }[];
  };
  expect(points.features).toHaveLength(1);
  expect(points.features[0].geometry.coordinates[0]).toBeCloseTo(30.0619, 5);
  expect(points.features[0].geometry.coordinates[1]).toBeCloseTo(-1.9441, 5);
  expect(points.features[0].properties.filename).toMatch(/^Photo /);
  await phone.close();
});
