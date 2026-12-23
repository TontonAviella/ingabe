// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { directoryEntry, MAX_SET_PHOTOS, photoSetProblem, photoSetZip, splitPhotoSet } from './photoSet';

const photo = (name: string, body = name, path?: string) =>
  Object.assign(new File([body], name, { lastModified: 1_764_500_000_000 }), { path });

const noop = () => undefined;

// What the ZIP holds, read from its table of contents (the server reads it the same way).
async function contents(zip: Blob) {
  const bytes = new Uint8Array(await zip.arrayBuffer());
  const v = new DataView(bytes.buffer);
  const end = bytes.length - 22;
  let at = v.getUint32(end + 16, true);
  return Array.from({ length: v.getUint16(end + 10, true) }, () => {
    const size = v.getUint32(at + 24, true);
    const nameLength = v.getUint16(at + 28, true);
    const local = v.getUint32(at + 42, true);
    const data = local + 30 + v.getUint16(local + 26, true);
    const entry = {
      name: new TextDecoder().decode(bytes.slice(at + 46, at + 46 + nameLength)),
      crc: v.getUint32(at + 16, true),
      body: new TextDecoder().decode(bytes.slice(data, data + size)),
    };
    at += 46 + nameLength + v.getUint16(at + 30, true);
    return entry;
  });
}

describe('splitPhotoSet', () => {
  it('makes one set of photos added together and leaves other files alone', () => {
    const files = [photo('a.JPG'), photo('field.tif'), photo('b.jpeg')];
    const { photos, others } = splitPhotoSet(files);
    expect(photos.map((f) => f.name)).toEqual(['a.JPG', 'b.jpeg']);
    expect(others.map((f) => f.name)).toEqual(['field.tif']);
  });

  it('takes the HEIC photos of an iPhone with the JPEGs', () => {
    expect(splitPhotoSet([photo('IMG_1.HEIC'), photo('b.jpeg'), photo('c.heif')]).photos).toHaveLength(3);
  });

  it('leaves a photo on its own as it is', () => {
    expect(splitPhotoSet([photo('a.jpg'), photo('b.tif')])).toMatchObject({ photos: [], others: [{ name: 'a.jpg' }, { name: 'b.tif' }] });
  });
});

it('says why a set is too big, and only then', () => {
  expect(photoSetProblem(Array(MAX_SET_PHOTOS).fill({ size: 1 }))).toBeNull();
  expect(photoSetProblem(Array(MAX_SET_PHOTOS + 1).fill({ size: 1 }))).toContain('at most 1,000');
  expect(photoSetProblem(Array(200).fill({ size: 100 * 1024 ** 2 }))).toContain('at most 15 GB');
});

describe('photoSetZip', () => {
  it('holds every photo whole, with its checksum', async () => {
    const zip = await photoSetZip([photo('b.jpg', '123456789'), photo('a.jpg', 'a longer photo body')], noop);
    expect(zip.name).toBe('2 photos.zip');
    const held = await contents(zip);
    expect(held.map((e) => [e.name, e.body])).toEqual([
      ['a.jpg', 'a longer photo body'],
      ['b.jpg', '123456789'],
    ]);
    expect(held[1].crc).toBe(0xcbf43926); // the published CRC-32 check value of "123456789"
  });

  it('keeps two photos that share a name', async () => {
    const zip = await photoSetZip(
      [photo('1.JPG', 'one', './100/1.JPG'), photo('1.JPG', 'two', './101/1.JPG'), photo('1.JPG', 'three', './100/1.JPG')],
      noop,
    );
    const held = await contents(zip);
    expect(new Set(held.map((e) => e.name))).toEqual(new Set(['100/1.JPG', '100/1 (2).JPG', '101/1.JPG']));
    expect(new Set(held.map((e) => e.body))).toEqual(new Set(['one', 'two', 'three']));
  });

  it('is the same ZIP whatever order the photos come in, so an interrupted upload resumes', async () => {
    const photos = [photo('a.jpg'), photo('b.jpg'), photo('c.jpg')];
    const [one, two] = [await photoSetZip(photos, noop), await photoSetZip([...photos].reverse(), noop)];
    expect(new Uint8Array(await two.arrayBuffer())).toEqual(new Uint8Array(await one.arrayBuffer()));
    expect(two.lastModified).toBe(one.lastModified);
  });
});

it('writes a photo past 4 GB with the ZIP64 position', () => {
  const offset = 6 * 1024 ** 3;
  const entry = { name: new TextEncoder().encode('a.jpg'), crc: 1, size: 2, modified: new Date() };
  const bytes = directoryEntry(entry, offset);
  const v = new DataView(bytes.buffer);
  expect(v.getUint32(42, true)).toBe(0xffffffff);
  expect(Number(v.getBigUint64(bytes.length - 8, true))).toBe(offset);
});
