import { describe, expect, it } from 'vitest';
import { hideInStyle, isHidden } from './layerVisibility';

const hidden = (source: unknown, ids: string[] | null, type = 'fill') => isHidden({ source, type }, ids);

describe('isHidden', () => {
  it('matches the layer id alone or after a prefix', () => {
    expect(hidden('Labc123', ['Labc123'])).toBe(true);
    expect(hidden('raster-source-Labc123', ['Labc123'])).toBe(true);
    expect(hidden('cog-source-Labc123', ['Lother', 'Labc123'])).toBe(true);
  });

  it('does not match another layer, a basemap or a layer without a source', () => {
    expect(hidden('Labc1234', ['Labc123'])).toBe(false);
    expect(hidden('satellite', ['Labc123'])).toBe(false);
    expect(hidden(undefined, ['Labc123'])).toBe(false);
    expect(hidden('Labc123', [])).toBe(false);
  });

  it('draws the drone map and the background alone until the list of layers is here', () => {
    expect(hidden('LroYSGyQTfpN', null)).toBe(true); // one of a parcel's five maps: which of them shows is not known yet
    expect(hidden('LroYSGyQTfpN', null, 'symbol')).toBe(true);
    expect(hidden('LMURAMBI0001', null, 'raster')).toBe(false);
    expect(hidden('raster-source-LMURAMBI0001', null, 'raster')).toBe(false);
    expect(hidden('registered-parcels', null, 'line')).toBe(false);
    expect(hidden(undefined, null, 'background')).toBe(false);
  });
});

describe('hideInStyle', () => {
  it('hides every drawn layer of a hidden layer and leaves the others alone', () => {
    const style = {
      layers: [
        { id: 'basemap', source: 'satellite' },
        { id: 'photo', source: 'raster-source-Lphoto', layout: { visibility: 'visible' } },
        { id: 'hex-fill', source: 'Lhex', layout: { 'line-cap': 'round' } },
        { id: 'hex-line', source: 'Lhex' },
        { id: 'background' },
      ],
    };
    hideInStyle(style, ['Lhex']);
    expect(style.layers[0].layout).toBeUndefined();
    expect(style.layers[1].layout).toEqual({ visibility: 'visible' });
    expect(style.layers[2].layout).toEqual({ 'line-cap': 'round', visibility: 'none' });
    expect(style.layers[3].layout).toEqual({ visibility: 'none' });
    expect(style.layers[4].layout).toBeUndefined();
  });
});
