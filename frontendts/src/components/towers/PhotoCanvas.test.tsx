import { useState } from 'react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { type CanvasTool, PhotoCanvas } from '@/components/towers/PhotoCanvas';
import { byButton, byText, click, findButton, findBy, findRole, findText, mount, pointer, unmountAll } from '@/test/dom';

// Looking closer at a photo: the buttons, the wheel and two fingers, and a box drawn while zoomed in lands on the same
// place of the photo. The window is 1000 x 700 and the photo 2000 x 1400, so it opens at half size from the corner.

const onDraw = vi.fn();

beforeEach(() => {
  const box = { x: 0, y: 0, left: 0, top: 0, right: 1000, bottom: 700, width: 1000, height: 700, toJSON: () => ({}) };
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue(box);
});
afterEach(() => {
  unmountAll();
  vi.restoreAllMocks();
  onDraw.mockReset();
});

function Canvas() {
  const [tool, setTool] = useState<CanvasTool>('draw');
  const rest = { boxes: [], selected: null, disabled: false, focus: null, onSelect: vi.fn(), onChange: vi.fn() };
  return <PhotoCanvas url="/p.jpg" width={2000} height={1400} alt="A tower" tool={tool} onToolChange={setTool} onDraw={onDraw} {...rest} />;
}
const picture = () => findBy(() => document.querySelector<HTMLImageElement>('[role="application"] img'), 'the photo');
/** Where the photo stands: its left and top edge and its size, on the screen. */
const stands = () => {
  const [x, y, scale] = (
    (document.querySelector('[role="application"] img')?.parentElement as HTMLElement).style.transform.match(/-?[\d.]+/g) ?? []
  ).map(Number);
  return { x, y, scale };
};
async function open() {
  mount(<Canvas />);
  const img = await picture();
  Object.defineProperty(img, 'naturalWidth', { value: 2000 });
  Object.defineProperty(img, 'naturalHeight', { value: 1400 });
  img.dispatchEvent(new Event('load'));
  await vi.waitFor(() => expect(byText('Loading the photo…')).toBeNull());
  return findRole('application');
}
const finger = (el: Element, type: string, pointerId: number, clientX: number, clientY: number) =>
  el.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, pointerId, pointerType: 'touch', clientX, clientY }));

it('comes closer and back by the buttons, and a box drawn then is on the same place of the photo', async () => {
  const canvas = await open();
  expect(stands()).toEqual({ x: 0, y: 0, scale: 0.5 });
  click(await findButton('Zoom in'));
  await vi.waitFor(() => expect(stands()).toEqual({ x: -250, y: -175, scale: 0.75 })); // around the middle of the window
  pointer(canvas, 'pointerdown', 500, 350);
  pointer(canvas, 'pointermove', 575, 425);
  pointer(canvas, 'pointerup', 575, 425);
  expect(onDraw.mock.calls).toEqual([[[1000, 700, 1100, 800]]]);

  click(await findButton('Zoom out'));
  await vi.waitFor(() => expect(stands().scale).toBeCloseTo(0.5));
  click(await findButton('Zoom in'));
  click(await findButton('Show the whole photo'));
  await vi.waitFor(() => expect(stands()).toEqual({ x: 0, y: 0, scale: 0.5 }));
});

it('the wheel keeps the place under the pointer still, and two fingers spread without drawing', async () => {
  const canvas = await open();
  const wheel = new WheelEvent('wheel', { deltaY: -400, clientX: 200, clientY: 100, bubbles: true, cancelable: true });
  canvas.dispatchEvent(wheel);
  expect(wheel.defaultPrevented).toBe(true); // the page behind neither scrolls nor zooms
  await vi.waitFor(() => expect(stands().scale).toBeGreaterThan(0.8));
  const { x, y, scale } = stands();
  expect([(200 - x) / scale, (100 - y) / scale].map(Math.round)).toEqual([400, 200]);

  click(await findButton('Show the whole photo'));
  await vi.waitFor(() => expect(stands().scale).toBe(0.5));
  finger(canvas, 'pointerdown', 1, 400, 300);
  finger(canvas, 'pointerdown', 2, 600, 300);
  finger(canvas, 'pointermove', 1, 300, 300);
  finger(canvas, 'pointermove', 2, 700, 300);
  await vi.waitFor(() => expect(stands().scale).toBeCloseTo(1));
  finger(canvas, 'pointercancel', 1, 300, 300);
  finger(canvas, 'pointerup', 2, 700, 300);

  // a call comes in while a box is being drawn: the box is dropped, not kept half drawn
  finger(canvas, 'pointerdown', 3, 400, 300);
  finger(canvas, 'pointermove', 3, 500, 400);
  finger(canvas, 'pointercancel', 3, 500, 400);
  expect(onDraw).not.toHaveBeenCalled();
});

it('one button changes between drawing and moving, and the buttons over the photo never draw on it', async () => {
  const canvas = await open();
  const move = await findButton('Move the photo instead of drawing');
  pointer(move, 'pointerdown', 980, 600);
  pointer(canvas, 'pointerup', 400, 300);
  expect(onDraw).not.toHaveBeenCalled();
  click(move);
  await findButton('Draw boxes');
  pointer(canvas, 'pointerdown', 300, 300);
  pointer(canvas, 'pointermove', 350, 320);
  pointer(canvas, 'pointerup', 350, 320);
  await vi.waitFor(() => expect(stands()).toEqual({ x: 50, y: 20, scale: 0.5 }));
  expect(onDraw).not.toHaveBeenCalled();
});

it('a photo that does not arrive is said, and nothing can be drawn on the empty place', async () => {
  mount(<Canvas />);
  (await picture()).dispatchEvent(new Event('error'));
  await findText('The photo could not be loaded.', 'p');
  const canvas = await findRole('application');
  pointer(canvas, 'pointerdown', 300, 300);
  pointer(canvas, 'pointerup', 400, 400);
  expect(onDraw).not.toHaveBeenCalled();
  expect(byButton('Zoom in')).not.toBeNull();
});
