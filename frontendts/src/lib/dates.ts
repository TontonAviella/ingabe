/** A day as it is written everywhere in Ingabe: "3 Dec 2026". "12/3/2026", which many browsers write by themselves, is
 * 3 December to some readers and 12 March to others. */
export function dayMonthYear(date: Date, timeZone?: string): string {
  return date.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric', timeZone });
}

/** The same without the year, for a day close to today: "3 Dec". */
export function dayMonth(date: Date): string {
  return date.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' });
}

/** With the time of day, as a clock shows it: "3 Dec 2026, 16:07". */
export function dayAndTime(date: Date): string {
  return `${dayMonthYear(date)}, ${date.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' })}`;
}
