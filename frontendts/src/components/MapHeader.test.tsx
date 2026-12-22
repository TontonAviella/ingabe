import { afterEach, describe, expect, it, vi } from 'vitest';
import { MapHeader } from '@/components/MapHeader';
import { MayEdit } from '@/lib/mayEdit';
import { findButton, findText, mount, unmountAll } from '@/test/dom';

vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn(() => new Promise(() => undefined)) }));

afterEach(unmountAll);

const header = <MapHeader projectId="P1" title="Murambi field map" place={['Karongi', 'Ruganda', 'Kivumu', 'Murambi']} />;
const titleBox = () => document.querySelector<HTMLInputElement>('header input');

describe('the name at the top of a map', () => {
  it('says which farm this is and where, and can be renamed and shared by those who may', async () => {
    mount(header);
    await findText('Ruganda');
    expect(titleBox()?.value).toBe('Murambi field map');
    expect(titleBox()?.closest('h1')).not.toBeNull(); // the page's main heading, for those who hear it
    await findButton(/Share/);
  });

  it('is only read by a person who may only look', async () => {
    mount(<MayEdit.Provider value={false}>{header}</MayEdit.Provider>);
    await findText('Murambi field map');
    expect(titleBox()).toBeNull();
    expect(document.querySelector('header button')).toBeNull();
  });
});
