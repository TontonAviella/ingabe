import { afterEach, describe, expect, it, vi } from 'vitest';
import { BackgroundPicker } from '@/components/BackgroundPicker';
import { findBy, mount, unmountAll } from '@/test/dom';

afterEach(unmountAll);

const choice = (name: string) =>
  findBy(() => [...document.querySelectorAll('label')].find((label) => label.textContent === name)?.querySelector('input') ?? null, name);

describe('choosing what lies under the farm', () => {
  it('shows each background by its name, the one in use marked, and gives back the one picked', async () => {
    const onChoose = vi.fn();
    mount(
      <BackgroundPicker
        names={['esri', 'streets', 'plain']}
        labels={{ esri: 'Satellite', streets: 'Streets' }}
        current="esri"
        onChoose={onChoose}
      />,
    );
    expect((await choice('Satellite')).checked).toBe(true);
    expect((await choice('plain')).checked).toBe(false); // one nobody named goes by its own name
    (await choice('Streets')).click();
    expect(onChoose).toHaveBeenCalledExactlyOnceWith('streets');
  });

  it('is not there when there is nothing to choose', async () => {
    const host = mount(<BackgroundPicker names={['esri']} labels={{}} current="esri" onChoose={vi.fn()} />);
    await new Promise((done) => setTimeout(done, 30));
    expect(host.textContent).toBe('');
  });
});
