// Photos added together upload as one ZIP, which the server turns into one photo inspection
// (src/services/photo_inspections.py), instead of one upload and one layer per photo.
//
// The ZIP is never built in memory: it is a Blob that points at the photos on disk, with the ZIP's own small
// headers between them (photos are stored, not compressed again). Each photo is read once for its checksum.

// The server's limits (MAX_PHOTOS and MAX_UNPACKED_BYTES in src/services/photo_inspections.py).
export const MAX_SET_PHOTOS = 1000;
export const MAX_SET_BYTES = 15 * 1024 ** 3;

const READ_BYTES = 4 * 1024 * 1024;
const MAX_U32 = 0xffffffff;
const UTF8_NAMES = 0x0800;

type DroppedFile = File & { path?: string };

/** Photos (JPEG, or HEIC as an iPhone saves them) added together make one set; every other file, and a photo on its own,
 * uploads as itself. */
export function splitPhotoSet(files: File[]): { photos: File[]; others: File[] } {
  const isPhoto = (f: File) => /\.(jpe?g|hei[cf])$/i.test(f.name);
  const photos = files.filter(isPhoto);
  return photos.length < 2 ? { photos: [], others: files } : { photos, others: files.filter((f) => !isPhoto(f)) };
}

/** Why a set cannot be uploaded, in words for the person, or null. */
export function photoSetProblem(photos: File[]): string | null {
  if (photos.length > MAX_SET_PHOTOS) {
    return `You added ${photos.length.toLocaleString('en')} photos. Add at most ${MAX_SET_PHOTOS.toLocaleString('en')} at a time.`;
  }
  const bytes = photos.reduce((sum, f) => sum + f.size, 0);
  if (bytes > MAX_SET_BYTES) {
    return `These photos are ${Math.ceil(bytes / 1024 ** 3)} GB. Add at most ${MAX_SET_BYTES / 1024 ** 3} GB at a time.`;
  }
  return null;
}

export const photoSetName = (photos: File[]) => `${photos.length} photos.zip`;

/** The photos as one ZIP. The same photos always give the same ZIP, so an interrupted upload can be resumed. */
export async function photoSetZip(photos: File[], onProgress: (share: number) => void): Promise<File> {
  const named = uniqueNames(photos).sort((a, b) => (a.name < b.name ? -1 : 1));
  const total = photos.reduce((sum, f) => sum + f.size, 0) || 1;
  const pieces: BlobPart[] = [];
  const directory: Uint8Array<ArrayBuffer>[] = [];
  let offset = 0;
  let read = 0;
  for (const { name, file } of named) {
    const crc = await crc32(file, (bytes) => {
      read += bytes;
      onProgress(read / total);
    });
    const entry = { name: new TextEncoder().encode(name), crc, size: file.size, modified: new Date(file.lastModified) };
    const header = localHeader(entry);
    pieces.push(header, file);
    directory.push(directoryEntry(entry, offset));
    offset += header.length + file.size;
  }
  const directoryBytes = directory.reduce((sum, d) => sum + d.length, 0);
  return new File([...pieces, ...directory, endOfZip(named.length, directoryBytes, offset)], photoSetName(photos), {
    type: 'application/zip',
    lastModified: Math.max(...photos.map((f) => f.lastModified)),
  });
}

// Two memory-card folders can hold the same file name: keep the folder, and number what is still the same.
function uniqueNames(photos: File[]): { name: string; file: File }[] {
  const seen = new Set<string>();
  return photos.map((file) => {
    const path = ((file as DroppedFile).path || file.webkitRelativePath || file.name).replace(/^[./\\]+/, '');
    let name = path;
    for (let n = 2; seen.has(name); n++) name = path.replace(/(\.[^.]+)$/, ` (${n})$1`);
    seen.add(name);
    return { name, file };
  });
}

interface Entry {
  name: Uint8Array;
  crc: number;
  size: number;
  modified: Date;
}

function record(length: number, write: (view: DataView<ArrayBuffer>) => void): Uint8Array<ArrayBuffer> {
  const bytes = new Uint8Array(length);
  write(new DataView(bytes.buffer));
  return bytes;
}

// The fields a local header and a directory entry share, from "version needed" to the name's length.
function writeCommon(v: DataView, at: number, e: Entry, version: number) {
  const d = e.modified;
  v.setUint16(at, version, true);
  v.setUint16(at + 2, UTF8_NAMES, true);
  v.setUint16(at + 4, 0, true); // stored
  v.setUint16(at + 6, (d.getHours() << 11) | (d.getMinutes() << 5) | (d.getSeconds() >> 1), true);
  v.setUint16(at + 8, (Math.max(0, d.getFullYear() - 1980) << 9) | ((d.getMonth() + 1) << 5) | d.getDate(), true);
  v.setUint32(at + 10, e.crc, true);
  v.setUint32(at + 14, e.size, true);
  v.setUint32(at + 18, e.size, true);
  v.setUint16(at + 22, e.name.length, true);
}

function localHeader(e: Entry): Uint8Array<ArrayBuffer> {
  const bytes = record(30 + e.name.length, (v) => {
    v.setUint32(0, 0x04034b50, true);
    writeCommon(v, 4, e, 20);
  });
  bytes.set(e.name, 30);
  return bytes;
}

/** One photo in the ZIP's table of contents. Past 4 GB its position needs the ZIP64 field. */
export function directoryEntry(e: Entry, offset: number): Uint8Array<ArrayBuffer> {
  const far = offset >= MAX_U32;
  const bytes = record(46 + e.name.length + (far ? 12 : 0), (v) => {
    v.setUint32(0, 0x02014b50, true);
    v.setUint16(4, far ? 45 : 20, true);
    writeCommon(v, 6, e, far ? 45 : 20);
    v.setUint16(30, far ? 12 : 0, true);
    v.setUint32(42, far ? MAX_U32 : offset, true);
    if (far) {
      const extra = 46 + e.name.length;
      v.setUint16(extra, 1, true);
      v.setUint16(extra + 2, 8, true);
      v.setBigUint64(extra + 4, BigInt(offset), true);
    }
  });
  bytes.set(e.name, 46);
  return bytes;
}

function endOfZip(count: number, directoryBytes: number, directoryAt: number): Uint8Array<ArrayBuffer> {
  const far = directoryAt >= MAX_U32;
  const start = far ? 76 : 0;
  return record(start + 22, (v) => {
    if (far) {
      v.setUint32(0, 0x06064b50, true);
      v.setBigUint64(4, 44n, true);
      v.setUint16(12, 45, true);
      v.setUint16(14, 45, true);
      v.setBigUint64(24, BigInt(count), true);
      v.setBigUint64(32, BigInt(count), true);
      v.setBigUint64(40, BigInt(directoryBytes), true);
      v.setBigUint64(48, BigInt(directoryAt), true);
      v.setUint32(56, 0x07064b50, true);
      v.setBigUint64(64, BigInt(directoryAt + directoryBytes), true);
      v.setUint32(72, 1, true);
    }
    v.setUint32(start, 0x06054b50, true);
    v.setUint16(start + 8, count, true);
    v.setUint16(start + 10, count, true);
    v.setUint32(start + 12, directoryBytes, true);
    v.setUint32(start + 16, far ? MAX_U32 : directoryAt, true);
  });
}

// CRC-32, eight bytes at a time (a set is many gigabytes).
const CRC_TABLES = (() => {
  const t = Array.from({ length: 8 }, () => new Uint32Array(256));
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    t[0][n] = c;
  }
  for (let n = 0; n < 256; n++) for (let k = 1; k < 8; k++) t[k][n] = (t[k - 1][n] >>> 8) ^ t[0][t[k - 1][n] & 255];
  return t;
})();

async function crc32(file: Blob, onRead: (bytes: number) => void): Promise<number> {
  const [t0, t1, t2, t3, t4, t5, t6, t7] = CRC_TABLES;
  let c = -1;
  for (let at = 0; at < file.size; at += READ_BYTES) {
    const b = new Uint8Array(await file.slice(at, at + READ_BYTES).arrayBuffer());
    let i = 0;
    for (; i + 8 <= b.length; i += 8) {
      c ^= b[i] | (b[i + 1] << 8) | (b[i + 2] << 16) | (b[i + 3] << 24);
      c =
        t7[c & 255] ^ t6[(c >>> 8) & 255] ^ t5[(c >>> 16) & 255] ^ t4[c >>> 24] ^ t3[b[i + 4]] ^ t2[b[i + 5]] ^ t1[b[i + 6]] ^ t0[b[i + 7]];
    }
    for (; i < b.length; i++) c = t0[(c ^ b[i]) & 255] ^ (c >>> 8);
    onRead(b.length);
  }
  return ~c >>> 0;
}
