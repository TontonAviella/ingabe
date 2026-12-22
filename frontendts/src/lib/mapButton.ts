import type { IControl } from 'maplibre-gl';

/** A button in the map's right-hand column, its name under its icon like the tools on the left. That column only moves the
 * map; what the map shows is decided in Layers. */
export class MapButton implements IControl {
  private container?: HTMLDivElement;

  constructor(
    private face: { icon: string; name: string; says: string },
    private onPress: () => void,
  ) {}

  onAdd(): HTMLElement {
    this.container = document.createElement('div');
    this.container.className = 'maplibregl-ctrl maplibregl-ctrl-group map-button';
    const button = document.createElement('button');
    button.type = 'button';
    button.title = this.face.says;
    button.innerHTML = `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${this.face.icon}</svg><span>${this.face.name}</span>`;
    button.addEventListener('click', () => this.onPress());
    this.container.appendChild(button);
    return this.container;
  }

  onRemove(): void {
    this.container?.remove();
  }
}

/** Back to all of it, from anywhere. */
export const WHOLE = '<path d="M8 3H5a2 2 0 0 0-2 2v3M21 8V5a2 2 0 0 0-2-2h-3M3 16v3a2 2 0 0 0 2 2h3M16 21h3a2 2 0 0 0 2-2v-3"/>';
