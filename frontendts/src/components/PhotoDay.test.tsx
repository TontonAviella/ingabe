import { apiFetch } from '@mundi/ee';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { PhotoDay } from '@/components/PhotoDay';
import type { PhotoDay as Day } from '@/hooks/usePhotoDay';
import { MayEdit } from '@/lib/mayEdit';
import { byButton, byText, click, findButton, findText, mount, unmountAll } from '@/test/dom';

vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));
const fetchMock = vi.mocked(apiFetch);
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

// A fake of get_photo_flight_day and say_photo_flight_day (src/routes/field_tap_routes.py): a day that is given is said
// in words and nothing is offered any more; a person who may only look is refused in the server's own sentence.
const WORDS: Record<string, string> = { '2026-11-30': '30 November 2026', '2026-12-01': '1 December 2026' };
const REFUSED = 'You do not have edit access to this layer';
function fakeServer(offered: Day['file_day'], given: string | null = null, mayEdit = true) {
  const said: (string | null)[] = [];
  fetchMock.mockImplementation(async (input, init) => {
    expect(String(input)).toBe('/api/layer/L1/field-taps/flown-on');
    if (init?.method !== 'PUT') return json({ flown_on: given, said: given && WORDS[given], file_day: given ? null : offered });
    const { day } = JSON.parse(String(init.body));
    if (!mayEdit) return json({ detail: REFUSED }, 403);
    said.push(day);
    given = day;
    return json({ flown_on: day });
  });
  return { said };
}

const type = (day: string) => {
  const box = document.querySelector<HTMLInputElement>('input[type="date"]') as HTMLInputElement;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(box, day);
  box.dispatchEvent(new Event('input', { bubbles: true }));
};

afterEach(() => {
  unmountAll();
  fetchMock.mockReset();
});

// Roger, 2026-11-22: "I thought you can read orthomosaic and know the date". A day the file or the drone's own photos
// give is offered; it becomes the photo's day only when a person takes it.
describe('the day a photo was flown, under its name in Layers', () => {
  it("offers the day of the drone's own photos, and takes it only when a person says so", async () => {
    const offer = 'Flown on 30 November 2026? The 172 drone photos of this place were taken that day.';
    const server = fakeServer({ day: '2026-11-30', said: offer });
    mount(<PhotoDay layerId="L1" name="Murambi" />);
    await findText(offer);
    expect(server.said).toEqual([]); // nothing is saved for them
    click(await findButton(/^Yes, it was flown that day$/));
    await findText('Flown 30 November 2026');
    expect(server.said).toEqual(['2026-11-30']);
    expect(byText(offer)).toBeNull();
    expect(byButton(/^Yes, it was flown that day$/)).toBeNull();
  });

  it('asks for the day when nothing gives one', async () => {
    const server = fakeServer({ day: null, said: 'This file does not say when it was flown.' });
    mount(<PhotoDay layerId="L1" name="Murambi" />);
    await findText('This file does not say when it was flown.');
    expect(byButton(/^Yes, it was flown that day$/)).toBeNull();
    click(await findButton('Say the day Murambi was flown'));
    expect((await findButton('Save')).disabled).toBe(true); // no day yet
    type('2026-12-01');
    await vi.waitFor(() => expect(byButton('Save')?.disabled).toBe(false));
    click(byButton('Save') as HTMLButtonElement);
    await findText('Flown 1 December 2026');
    expect(server.said).toEqual(['2026-12-01']);
  });

  it('can be changed or left as it is, and a refusal is said in the words of the server', async () => {
    const server = fakeServer(null, '2026-11-30', false);
    mount(<PhotoDay layerId="L1" name="Murambi" />);
    await findText('Flown 30 November 2026');
    click(await findButton('Change the day Murambi was flown'));
    await vi.waitFor(() => expect(document.querySelector<HTMLInputElement>('input[type="date"]')?.value).toBe('2026-11-30'));
    click(await findButton('Cancel'));
    await findText('Flown 30 November 2026');
    click(await findButton('Change the day Murambi was flown'));
    click(await findButton('Save'));
    await findText(REFUSED);
    expect(server.said).toEqual([]);
  });

  it('tells a person who may only look the day, and asks them nothing', async () => {
    const look = (
      <MayEdit.Provider value={false}>
        <PhotoDay layerId="L1" name="Murambi" />
      </MayEdit.Provider>
    );
    fakeServer(null, '2026-11-30', false);
    mount(look);
    await findText('Flown 30 November 2026');
    expect(document.querySelector('button')).toBeNull();
    unmountAll();
    fakeServer({ day: '2026-11-30', said: 'Flown on 30 November 2026? The file says so.' });
    const host = mount(look);
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(host.textContent).toBe('');
  });

  it('says nothing under a layer that is no photo of a farm', async () => {
    fetchMock.mockResolvedValue(json({ detail: 'Field outlines are for farm photos.' }, 404));
    const host = mount(<PhotoDay layerId="L1" name="Tower" />);
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(host.textContent).toBe('');
  });
});
