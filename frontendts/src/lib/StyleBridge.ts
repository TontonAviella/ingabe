// Copyright (C) 2025 Ingabe Ltd.
//
// This program is free software: you can redistribute it and/or modify
// it under the terms of the GNU Affero General Public License as published by
// the Free Software Foundation, either version 3 of the License, or
// (at your option) any later version.

import type { Map as MLMap, StyleSpecification } from 'maplibre-gl';

type ReplayFn = () => void;
type CleanupFn = () => void;

/**
 * Changes the map's style; the only way to do so in this app. The 3D hills come off first, off the map and out of the new
 * style (one made from the map's own style names them), and TerrainOverlay puts them back on 'style.load'. MapLibre (5.18) cannot take them off itself while it compares two styles: it then throws the
 * whole map away and builds it anew, and until that is done it draws hills on a map that has no projection yet, which
 * fails ("shaderPreludeCode").
 */
export function changeStyle(map: MLMap, style: StyleSpecification): void {
  if (map.getTerrain()) map.setTerrain(null);
  const flat = { ...style };
  delete flat.terrain;
  map.setStyle(flat);
}

/**
 * StyleBridge protects imperatively-added map sources/layers from being
 * wiped by atomic `map.setStyle()` calls (used by mundi.ai's server-driven
 * LLM symbology pipeline).
 *
 * Controls that add sources/layers (MeasureControl, InspectControl, etc.)
 * register a replay callback. After every `style.load` event (which fires
 * after setStyle), all registered callbacks are invoked so controls can
 * re-add their sources and layers.
 */
export class StyleBridge {
  private _map: MLMap;
  private _replayers = new Set<ReplayFn>();
  private _bound: () => void;

  constructor(map: MLMap) {
    this._map = map;
    this._bound = this._onStyleLoad.bind(this);
    map.on('style.load', this._bound);
  }

  /**
   * Register a callback that re-adds sources/layers after setStyle().
   * The callback should check `map.getSource(id)` before adding to
   * avoid duplicates. Returns an unsubscribe function.
   */
  onStyleReset(replay: ReplayFn): CleanupFn {
    this._replayers.add(replay);
    return () => {
      this._replayers.delete(replay);
    };
  }

  private _onStyleLoad() {
    for (const replay of this._replayers) {
      try {
        replay();
      } catch (e) {
        console.warn('[StyleBridge] replay callback failed:', e);
      }
    }
  }

  destroy() {
    try {
      this._map.off('style.load', this._bound);
    } catch (_) {
      // Map may already be destroyed
    }
    this._replayers.clear();
  }
}
