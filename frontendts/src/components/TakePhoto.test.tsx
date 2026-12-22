import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { click, findButton, findText, mount, unmountAll } from '@/test/dom';
import { TakePhoto } from './TakePhoto';

type Found = (at: { coords: { latitude: number; longitude: number; accuracy: number }; timestamp: number }) => void;
type Lost = (why: { code: number; PERMISSION_DENIED: number }) => void;
let found: Found;
let lost: Lost;
const clearWatch = vi.fn();

const phoneSays = (accuracy: number, timestamp = Date.UTC(2026, 11, 22, 15, 5, 30)) =>
  found({ coords: { latitude: -1.9441, longitude: 30.0619, accuracy }, timestamp });

beforeEach(() => {
  clearWatch.mockClear();
  vi.stubGlobal('navigator', {
    geolocation: {
      watchPosition: (ok: Found, no: Lost) => {
        found = ok;
        lost = no;
        return 7;
      },
      clearWatch,
    },
  });
  URL.createObjectURL = vi.fn(() => `blob:${Math.random()}`);
  URL.revokeObjectURL = vi.fn();
});
afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
});

function shoot() {
  const camera = document.querySelector<HTMLInputElement>('input[type=file]');
  if (!camera) throw new Error('no camera');
  Object.defineProperty(camera, 'files', { configurable: true, value: [new File(['x'], 'image.jpg', { type: 'image/jpeg' })] });
  camera.dispatchEvent(new Event('change', { bubbles: true }));
}

async function open() {
  const onAdd = vi.fn();
  const onClose = vi.fn();
  mount(<TakePhoto isOpen onClose={onClose} onAdd={onAdd} />);
  await findText('Finding where you are…');
  return { onAdd, onClose };
}

describe('Take a photo', () => {
  it("opens the phone's back camera", async () => {
    await open();
    await findButton('Open the camera');
    const camera = document.querySelector('input[type=file]');
    expect(camera?.getAttribute('capture')).toBe('environment');
    expect(camera?.getAttribute('accept')).toBe('image/*');
  });

  it('sends each photo with all that the phone said of its place around then', async () => {
    const { onAdd, onClose } = await open();
    phoneSays(1500);
    await findText('Ingabe knows where you are, to within 1.5 km.');
    shoot();
    await findButton('Add this photo');
    phoneSays(5.8, Date.UTC(2026, 11, 22, 15, 5, 33));
    await findText('Ingabe knows where you are, to within 6 m.');
    click(await findButton('Add this photo'));
    await vi.waitFor(() => expect(onAdd).toHaveBeenCalled());
    const [photos, takenHere] = onAdd.mock.calls[0];
    expect(photos[0].name).toMatch(/^Photo \d{4}-\d\d-\d\d \d\d\.\d\d\.\d\d\.jpg$/); // not "image.jpg", as every phone calls it
    expect(takenHere.map((p: { error_m: number }) => p.error_m)).toEqual([1500, 5.8]);
    for (const place of takenHere) {
      expect(place).toMatchObject({ filename: photos[0].name, lat: -1.9441, lon: 30.0619 });
      expect(place.at).toMatch(/[+-]\d\d:\d\d$/); // a time without its zone could be any
    }
    expect(new Date(takenHere[1].at).getTime()).toBe(Date.UTC(2026, 11, 22, 15, 5, 33));
    expect(onClose).toHaveBeenCalled();
  });

  it('waits for the place of a photo while the phone is still finding it', async () => {
    await open();
    shoot();
    const add = (await findButton('Add this photo')) as HTMLButtonElement;
    expect(add.disabled).toBe(true);
    phoneSays(12);
    await vi.waitFor(() => expect(add.disabled).toBe(false));
    shoot(); // the next photo: it may be taken elsewhere, so the phone is asked again
    await vi.waitFor(() => expect(add.disabled).toBe(true));
    phoneSays(9);
    await vi.waitFor(() => expect(add.disabled).toBe(false));
  });

  it('says so when it may not know the place, and leaves the photo to its owner', async () => {
    await open();
    shoot();
    lost({ code: 1, PERMISSION_DENIED: 1 });
    await findText(/^Ingabe may not see where you are\./);
    expect(((await findButton('Add this photo')) as HTMLButtonElement).disabled).toBe(false); // its camera may have saved it
  });

  it('keeps what it knew when the phone loses its place for a moment', async () => {
    await open();
    phoneSays(8);
    await findText(/to within 8 m/);
    lost({ code: 3, PERMISSION_DENIED: 1 });
    await findText(/to within 8 m/);
  });

  it('takes several, and one can be left out', async () => {
    const { onAdd } = await open();
    phoneSays(8);
    shoot();
    await findButton('Take another');
    shoot();
    await findButton('Add 2 photos');
    click(await findButton('Leave out photo 1'));
    await findButton('Add this photo');
    phoneSays(8);
    await vi.waitFor(async () => expect(((await findButton('Add this photo')) as HTMLButtonElement).disabled).toBe(false));
    click(await findButton('Add this photo'));
    await vi.waitFor(() => expect(onAdd.mock.calls[0]?.[0]).toHaveLength(1));
  });
});

it('reads the place only while the window is open', async () => {
  mount(<TakePhoto isOpen={false} onClose={vi.fn()} onAdd={vi.fn()} />);
  await new Promise((r) => setTimeout(r, 20));
  expect(clearWatch).not.toHaveBeenCalled();
  await open();
  unmountAll();
  expect(clearWatch).toHaveBeenCalledWith(7);
});
