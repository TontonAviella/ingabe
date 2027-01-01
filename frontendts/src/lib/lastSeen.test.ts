import { beforeEach, describe, expect, it } from 'vitest';
import { newSinceLastVisit, openedAnew } from '@/lib/lastSeen';

const FARM = 'photo|satellite_plants';

describe('a newer picture since the last visit', () => {
  beforeEach(() => {
    localStorage.clear();
    openedAnew();
  });

  it('nothing is new the first time, and the same picture is not new the next time', () => {
    expect(newSinceLastVisit(FARM, '2026-12-22')).toBe(false);
    openedAnew();
    expect(newSinceLastVisit(FARM, '2026-12-22')).toBe(false);
  });

  it('a newer one is new for the whole visit, and not on the next', () => {
    newSinceLastVisit(FARM, '2026-12-22');
    openedAnew();
    expect(newSinceLastVisit(FARM, '2026-12-27')).toBe(true);
    expect(newSinceLastVisit(FARM, '2026-12-27')).toBe(true); // the key is drawn again, the map opened again
    openedAnew();
    expect(newSinceLastVisit(FARM, '2026-12-27')).toBe(false);
  });

  it('one that comes while the map is open is new, each land and each map has its own day, and an older one is never new', () => {
    newSinceLastVisit(FARM, '2026-12-22');
    newSinceLastVisit('photo|satellite_soil_moisture', '2026-12-10');
    openedAnew();
    expect(newSinceLastVisit(FARM, '2026-12-22')).toBe(false);
    expect(newSinceLastVisit(FARM, '2026-12-27')).toBe(true);
    expect(newSinceLastVisit('photo|satellite_soil_moisture', '2026-12-10')).toBe(false);
    openedAnew();
    expect(newSinceLastVisit(FARM, '2026-12-19')).toBe(false); // ESA took the newer one back
    openedAnew();
    expect(newSinceLastVisit(FARM, '2026-12-27')).toBe(false);
  });
});
