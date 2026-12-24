import { afterEach, describe, expect, it } from 'vitest';
import { FieldYear } from '@/components/FieldYear';
import { findBy, mount, unmountAll } from '@/test/dom';

afterEach(unmountAll);

const words = () => document.querySelector('figure')?.textContent ?? '';
const drawn = () => findBy(() => document.querySelector('figure'), 'the drawing');
const read = () => document.querySelector('svg[role="img"]')?.getAttribute('aria-label') ?? '';

describe('one field through the year', () => {
  it('says its newest figure, its best day and how many days it was seen, on the map’s days and not the reader’s', async () => {
    mount(
      <FieldYear
        year={[
          ['2025-11-24', 0.56],
          ['2026-05-21', 0.66],
          ['2026-10-23', 0.18],
          ['2026-12-22', 0.56],
        ]}
      />,
    );
    await drawn();
    expect(words()).toContain('NDVI 0.56');
    expect(words()).toContain('22 Dec');
    expect(words()).toContain('Greenest on 21 May, NDVI 0.66. Seen on 4 clear days.');
    expect(read()).toContain('4 clear days from 24 Nov 2025 to 22 Dec 2026. Greenest on 21 May 2026 (NDVI 0.66), now 0.56.');
  });

  it('says so when it is greener now than all year', async () => {
    mount(
      <FieldYear
        year={[
          ['2025-11-24', 0.4],
          ['2026-10-23', 0.03],
          ['2026-12-22', 0.61],
        ]}
      />,
    );
    await drawn();
    expect(words()).toContain('Greener now than on any of the 3 clear days since 24 Nov 2025.');
  });
});
