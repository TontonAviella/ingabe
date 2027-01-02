import type { OpenParcel } from '@/hooks/useParcels';

/** A made-up registered parcel. */
export const parcel = (number: string, more: Partial<OpenParcel['parcel']['properties']> = {}): OpenParcel => ({
  parcel: {
    type: 'Feature',
    geometry: { type: 'Polygon', coordinates: [] },
    properties: {
      upi: `9/01/01/01/${number}`,
      number,
      size: '0.27 ha (2,725 m²)',
      at: [30.1, -2.1],
      village: 'Made up',
      cell: 'A cell',
      sector: 'A sector',
      district: 'A district',
      use: 'Agriculture zone',
      farm: true,
      area_m2: 2725,
      ...more,
    },
  },
  read_on: '2026-12-28',
  source: 'The parcel map',
  lines_m: 2,
  too_small: { under_m2: 100, says: 'Too small for the satellite, which sees squares of 10 by 10 m.' },
});
