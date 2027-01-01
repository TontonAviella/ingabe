import { afterEach, describe, expect, it, vi } from 'vitest';
import { LayerListItem } from '@/components/LayerListItem';
import { mount, unmountAll, unnamedControls } from '@/test/dom';

// One row of the map's layer list: every button a screen reader reaches has a name (the options button is an icon
// only), and a drone photo's row carries its name alone, no "Raster" type word or EPSG code.

afterEach(() => unmountAll());

const nameBox = () => document.querySelector<HTMLInputElement>('input[aria-label="Layer name"]');

async function row(props: Partial<React.ComponentProps<typeof LayerListItem>> = {}) {
  mount(
    <ul>
      <li>
        <LayerListItem
          name="Cyampirita_Orthophoto"
          layerId="L1"
          isVisible
          onToggleVisibility={vi.fn()}
          onRename={vi.fn()}
          dropdownActions={{ zoom: { label: 'Zoom to layer', action: vi.fn() } }}
          {...props}
        />
      </li>
    </ul>,
  );
  await vi.waitFor(() => expect(nameBox()?.value).toBe(props.name ?? 'Cyampirita_Orthophoto'));
}

describe('a layer row', () => {
  it('names every control, the options button included', async () => {
    await row();
    expect(document.querySelector('button[aria-label="Options for Cyampirita_Orthophoto"]')).not.toBeNull();
    expect(unnamedControls()).toEqual([]);
  });

  it('says what a press on the eye will do, and says it once', async () => {
    await row({ isVisible: false });
    const eye = document.querySelector('button[aria-label="Show layer Cyampirita_Orthophoto"]');
    expect(eye).not.toBeNull();
    expect(eye?.hasAttribute('aria-pressed')).toBe(false); // "Show layer, not pressed" leaves one to work out which it is
  });

  it('shows the name alone for a drone photo', async () => {
    await row({ normalText: undefined });
    expect(document.body.textContent ?? '').not.toMatch(/Raster|EPSG/);
  });

  it('keeps a new name when the list is closed right after typing it, and saves it once', async () => {
    const onRename = vi.fn();
    await row({ onRename });
    const box = nameBox() as HTMLInputElement;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(box, 'East field');
    box.dispatchEvent(new Event('input', { bubbles: true }));
    await vi.waitFor(() => expect(nameBox()?.value).toBe('East field'));
    unmountAll();
    await vi.waitFor(() => expect(onRename.mock.calls).toEqual([['L1', 'East field']]));
    await new Promise((done) => setTimeout(done, 1100));
    expect(onRename).toHaveBeenCalledTimes(1);
  });

  it("shows a shape layer's count", async () => {
    await row({ name: 'Plots', normalText: '445' });
    expect(document.body.textContent).toContain('445');
  });
});
