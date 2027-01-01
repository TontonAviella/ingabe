import { expect, it } from 'vitest';
import type { UploadingFile } from '@/lib/frontend-types';
import { photoSetName } from '@/lib/photoSet';
import { uploadLine } from '@/lib/uploadLine';

const file = (name: string, progress: number, status: UploadingFile['status'] = 'uploading'): UploadingFile => ({
  id: name,
  file: new File([], name),
  progress,
  status,
});

const photos = Array.from({ length: 172 }, (_, i) => new File([], `${i}.jpg`));

it('says what goes up and how far it is, until it is on the map', () => {
  expect(uploadLine([])).toBeNull();
  expect(uploadLine([file(photoSetName(photos), 0)])).toBe('Adding 172 photos: 0%');
  expect(uploadLine([file(photoSetName(photos), 46)])).toBe('Adding 172 photos: 50%');
  expect(uploadLine([file(photoSetName(photos), 91.9)])).toBe('Adding 172 photos: 95%');
  expect(uploadLine([file(photoSetName(photos), 92)])).toBe('Getting 172 photos ready…');
  expect(uploadLine([file(photoSetName(photos), 100, 'completed')])).toBeNull();
  expect(uploadLine([file(photoSetName(photos), 40, 'error')])).toBeNull();
});

it('takes several files together, and leaves the name of a packed file somebody added', () => {
  expect(uploadLine([file('fields.zip', 0)])).toBe('Adding fields.zip: 0%');
  expect(uploadLine([file('a.tif', 92), file('b.tif', 0), file('c.tif', 100, 'completed')])).toBe('Adding 2 files: 50%');
  expect(uploadLine([file('a.tif', 98), file('b.tif', 95)])).toBe('Getting 2 files ready…');
});
