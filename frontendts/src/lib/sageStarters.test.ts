import { describe, expect, it } from 'vitest';
import { FARM_PHOTO_STARTERS, FARM_STARTERS, sageStarters, TOWER_STARTERS } from '@/lib/sageStarters';

const said = (starters: { label: string }[]) => starters.map((one) => one.label);

describe('the questions Sage offers first', () => {
  // 21 Dec 2026: on a photo taken in warm, low sun Sage offered the questions the photo cannot answer
  it("are the photo's own when the server wrote some, even when that is none", () => {
    const own = [{ label: 'How dry was it?', prompt: 'How dry was the soil in the days before this photo?' }];
    expect(sageStarters(true, true, own)).toEqual(own);
    expect(sageStarters(true, true, [])).toEqual([]);
  });

  it('fall back to standing ones by what the map holds', () => {
    expect(said(sageStarters(true, true))).toEqual(FARM_PHOTO_STARTERS);
    expect(said(sageStarters(true, false))).toEqual(FARM_STARTERS);
    expect(said(sageStarters(false, true))).toEqual(TOWER_STARTERS);
  });
});
