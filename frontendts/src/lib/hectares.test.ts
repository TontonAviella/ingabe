import { describe, expect, it } from 'vitest';
import { hectares } from '@/lib/hectares';

describe('the size of a piece of land', () => {
  it('is in the unit and to the digits its outline supports', () => {
    expect([1.62, 0.18, 0.05].map((area) => hectares(area))).toEqual(['1.6 ha', '0.18 ha', '0.05 ha']);
    expect([0.0212, 0.0064, 0.0004].map((area) => hectares(area))).toEqual(['210 m²', '64 m²', 'under 10 m²']);
  });

  it('keeps the unit it is said in already: "660 m²" is not "0.07 ha" the moment its line is moved', () => {
    expect(hectares(0.0681, '660 m²')).toBe('680 m²');
    expect(hectares(0.1031, '660 m²')).toBe('1,030 m²');
    expect(hectares(0.0681, '0.07 ha')).toBe('0.07 ha');
  });
});
