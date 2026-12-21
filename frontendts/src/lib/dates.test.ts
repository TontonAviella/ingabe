import { expect, it, vi } from 'vitest';
import { dayAndTime, dayMonth, dayMonthYear } from '@/lib/dates';
import { formatRelativeTime } from '@/lib/utils';

it('writes a day the same way in every browser, the day before the month', () => {
  const day = new Date(2026, 11, 3, 16, 7);
  expect([dayMonthYear(day), dayMonth(day), dayAndTime(day)]).toEqual(['3 Dec 2026', '3 Dec', '3 Dec 2026, 16:07']);
  vi.useFakeTimers({ now: new Date(2026, 11, 22) });
  expect(formatRelativeTime(day.toISOString())).toBe('3 Dec 2026'); // "12/3/2026" until 2026-12-22
  vi.useRealTimers();
});
