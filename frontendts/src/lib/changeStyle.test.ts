import type { Map as MLMap, StyleSpecification } from 'maplibre-gl';
import { expect, it, vi } from 'vitest';
import { changeStyle } from '@/lib/StyleBridge';

const style: StyleSpecification = { version: 8, sources: {}, layers: [] };

function mapWithHills(on: boolean) {
  const calls: string[] = [];
  const map = {
    getTerrain: vi.fn(() => (on ? { source: 'rw-terrain-dem' } : null)),
    setTerrain: vi.fn((terrain: unknown) => calls.push(`hills ${terrain === null ? 'off' : 'on'}`)),
    setStyle: vi.fn((next: StyleSpecification) => calls.push('terrain' in next ? 'style with hills' : 'style')),
  };
  return { map: map as unknown as MLMap, calls };
}

it('takes the hills off before the style changes', () => {
  const { map, calls } = mapWithHills(true);
  changeStyle(map, style);
  expect(calls).toEqual(['hills off', 'style']);
});

it('only changes the style of a map without hills', () => {
  const { map, calls } = mapWithHills(false);
  changeStyle(map, style);
  expect(calls).toEqual(['style']);
});

it('takes them out of a style made from the map as it was', () => {
  const { map, calls } = mapWithHills(true);
  changeStyle(map, { ...style, terrain: { source: 'rw-terrain-dem' } });
  expect(calls).toEqual(['hills off', 'style']);
});

it('is the only way the app changes a style', () => {
  const files = import.meta.glob<string>(['/src/**/*.{ts,tsx}', '!/src/**/*.test.*'], { query: '?raw', import: 'default', eager: true });
  const direct = Object.entries(files).filter(([, text]) => /^(?!\s*(\/\/|\*)).*\bmap\.setStyle\(/m.test(text));
  expect(direct.map(([file]) => file)).toEqual(['/src/lib/StyleBridge.ts']);
});
