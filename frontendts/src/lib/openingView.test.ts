import { describe, expect, it } from 'vitest';
import { openingBox, shownAtFirst } from '@/lib/openingView';
import type { MapLayer } from '@/lib/types';

const farm: MapLayer = { id: 'farm', name: 'Murambi', type: 'raster', bounds: [29.523, -2.03, 29.526, -2.027] };
const dots = (bounds: number[] | undefined): MapLayer => ({
  id: 'dots',
  name: '172 photos',
  type: 'vector',
  metadata: { original_format: 'photo_zip' },
  bounds,
});

describe('where a map opens', () => {
  // 21 Dec 2026: one photo taken on the way to the farm made the farm a patch in the middle of the screen
  it('opens on the farm, not on everything a stray photo reaches', () => {
    expect(openingBox([dots([29.4, -2.2, 29.53, -2.0]), farm])).toEqual(farm.bounds);
  });

  it('holds every farm photo of the map', () => {
    const second: MapLayer = { ...farm, id: 'second', bounds: [29.53, -2.04, 29.532, -2.035] };
    expect(openingBox([farm, second])).toEqual([29.523, -2.04, 29.532, -2.027]);
  });

  it('opens on its layers when it has no farm photo, a country-wide picture being a background', () => {
    const country: MapLayer = { id: 'rain', name: 'Rain', type: 'raster', bounds: [28.8, -2.9, 30.9, -1.0] };
    expect(openingBox([country])).toEqual(country.bounds);
    expect(openingBox([country, farm])).toEqual(farm.bounds);
  });

  it('leaves the choice to the server when nothing says where the map is', () => {
    expect(openingBox([])).toBeNull();
    expect(openingBox([{ ...farm, bounds: undefined }])).toBeNull();
    expect(openingBox([{ ...farm, bounds: [29.5, Number.NaN, 29.6, -2] }])).toBeNull();
    expect(openingBox([{ id: 'world', name: 'World', type: 'vector', bounds: [-180, -85, 180, 85] }])).toBeNull();
  });
});

describe('which layers show before anyone chose', () => {
  it('keeps the places photos were taken from off the farm they made', () => {
    const places = dots([29.522, -2.031, 29.527, -2.026]);
    expect(shownAtFirst(places, [places, farm])).toBe(false);
    expect(shownAtFirst(farm, [places, farm])).toBe(true);
  });

  it("shows photos taken on the ground on top of the drone's map", () => {
    const phone = {
      ...dots([29.522, -2.031, 29.527, -2.026]),
      metadata: { original_format: 'photo_zip', photo_inspection: { on_ground: 4 } },
    };
    expect(shownAtFirst(phone, [phone, farm])).toBe(true);
    expect(shownAtFirst({ ...phone, metadata: { original_format: 'photo_zip', photo_inspection: { on_ground: 0 } } }, [phone, farm])).toBe(
      false,
    );
  });

  it('shows them where they are all there is to see', () => {
    const elsewhere = dots([30.1, -1.9, 30.2, -1.8]);
    expect(shownAtFirst(elsewhere, [elsewhere])).toBe(true);
    expect(shownAtFirst(elsewhere, [elsewhere, farm])).toBe(true);
    expect(shownAtFirst(dots(undefined), [farm])).toBe(true);
  });
});
