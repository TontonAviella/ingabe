import { describe, expect, it } from 'vitest';
import { inspectionPhotoUrl, isPhotoInspectionLayer, photoRows } from './inspectionPhoto';

const SHA = 'a'.repeat(64);

describe('inspectionPhotoUrl', () => {
  it('points at the layer photo route for a camera point', () => {
    expect(inspectionPhotoUrl('LabcDEF12345', { sha256: SHA, photo_key: `inspections/P1/LabcDEF12345/${SHA}.jpg` })).toBe(
      `/api/layer/LabcDEF12345/photos/${SHA}`,
    );
  });

  it('gives nothing for ordinary features or a malformed hash', () => {
    expect(inspectionPhotoUrl('LabcDEF12345', { name: 'Field 3' })).toBeNull();
    expect(inspectionPhotoUrl('LabcDEF12345', { sha256: SHA })).toBeNull();
    expect(inspectionPhotoUrl('LabcDEF12345', { sha256: '../x', photo_key: 'k' })).toBeNull();
    expect(inspectionPhotoUrl(undefined, { sha256: SHA, photo_key: 'k' })).toBeNull();
    expect(inspectionPhotoUrl('LabcDEF12345', null)).toBeNull();
  });
});

describe('isPhotoInspectionLayer', () => {
  it('knows the camera points made from a ZIP of photos or one photo', () => {
    expect(isPhotoInspectionLayer({ id: 'L1', name: 'Mast 12', type: 'vector', metadata: { original_format: 'photo_zip' } })).toBe(true);
    expect(isPhotoInspectionLayer({ id: 'L2', name: 'One shot', type: 'vector', metadata: { original_format: 'photo' } })).toBe(true);
  });

  it('leaves out other layers', () => {
    expect(isPhotoInspectionLayer({ id: 'L3', name: 'Sites', type: 'vector', metadata: { original_format: 'geojson' } })).toBe(false);
    expect(isPhotoInspectionLayer({ id: 'L4', name: 'Ortho', type: 'raster', metadata: { original_format: 'photo' } })).toBe(false);
    expect(isPhotoInspectionLayer({ id: 'L5', name: 'Old', type: 'vector' })).toBe(false);
  });
});

describe("where a phone's photo was taken", () => {
  const place = (facts: Record<string, unknown>) => photoRows(facts).find((row) => row.label === 'Place')?.value;

  it('is said in words only when the phone was not sure', () => {
    expect(place({ position_error_m: 5.8 })).toBeUndefined();
    expect(place({ position_error_m: null })).toBeUndefined(); // a drone's photo says nothing of it
    expect(place({})).toBeUndefined();
    expect(place({ position_error_m: 3781.5 })).toBe('May be 3.8 km off: the phone was not sure');
    expect(place({ position_error_m: 165 })).toBe('May be 150 m off: the phone was not sure');
  });

  it('names the photo whose place it was given', () => {
    expect(place({ position_error_m: 35.2, placed_by: 'IMG_0002.jpeg' })).toBe(
      'As IMG_0002.jpeg, taken moments apart: the phone was not yet sure',
    );
  });
});
