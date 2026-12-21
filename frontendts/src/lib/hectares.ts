/** An area in the unit and to the digits the outline supports: square metres for small fields (a hectare figure with
 * two decimals would print "0.00 ha" for a real 40 m² field), to the nearest 10 m² once there are 100 of them.
 * `like`: how this land's size is said already. Square metres stay square metres, so "660 m²" does not turn into
 * "0.07 ha" the moment its line is moved. */
export function hectares(value: number, like?: string): string {
  if (!like?.endsWith('m²')) {
    if (value >= 1) return `${value.toFixed(1)} ha`;
    if (value >= 0.05) return `${value.toFixed(2)} ha`;
  }
  const m2 = value * 10_000;
  if (m2 < 10) return 'under 10 m²';
  return `${(m2 >= 100 ? Math.round(m2 / 10) * 10 : Math.round(m2)).toLocaleString('en-US')} m²`;
}
