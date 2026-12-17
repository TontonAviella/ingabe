import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, expect, test, vi } from 'vitest';
import { CropPicker } from './CropPicker';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const options = [
  { id: 'beans', label: 'Beans' },
  { id: 'irish_potato', label: 'Irish potato' },
  { id: 'fallow_or_bare', label: 'Fallow or bare', alone: true },
  { id: 'sorghum', label: 'Sorghum' },
];
let root: Root | null = null;
let host: HTMLElement;

function show(named: string[] = [], most = 2) {
  const onSave = vi.fn();
  host = document.body.appendChild(document.createElement('div'));
  root = createRoot(host);
  act(() => root?.render(<CropPicker where="Field 7" options={options} most={most} named={named} saving={false} onSave={onSave} />));
  return onSave;
}
const button = (text: string) => [...host.querySelectorAll('button')].find((b) => b.textContent?.startsWith(text)) as HTMLButtonElement;
const tap = (text: string) => act(() => button(text).click());

afterEach(() => {
  act(() => root?.unmount());
  host.remove();
});

test('several crops are saved together, the first one tapped as the main crop', () => {
  const onSave = show();
  expect(button('Save')).toBeUndefined(); // nothing chosen yet
  tap('Beans');
  tap('Irish potato');
  expect(button('Beans').textContent).toBe('Beans · main');
  expect(button('Beans').getAttribute('aria-pressed')).toBe('true');
  tap('Save');
  expect(onSave).toHaveBeenCalledWith(['beans', 'irish_potato']);
});

test('bare ground is never mixed with a crop, and no more crops are taken than a plot can hold', () => {
  const onSave = show();
  tap('Beans');
  tap('Fallow or bare');
  tap('Save');
  expect(onSave).toHaveBeenLastCalledWith(['fallow_or_bare']);
  tap('Beans');
  tap('Irish potato');
  tap('Other crops');
  expect(button('Sorghum').disabled).toBe(true);
});

test('two taps before the screen redraws keep both crops', () => {
  const onSave = show();
  act(() => {
    button('Beans').click();
    button('Irish potato').click();
  });
  tap('Save');
  expect(onSave).toHaveBeenCalledWith(['beans', 'irish_potato']);
});

test('what was named can be taken off again', () => {
  const onSave = show(['beans']);
  tap('Beans');
  tap('Save');
  expect(onSave).toHaveBeenCalledWith([]);
});
