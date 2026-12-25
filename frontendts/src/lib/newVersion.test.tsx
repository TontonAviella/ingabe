import { useState } from 'react';
import { toast } from 'sonner';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount, unmountAll } from '@/test/dom';
import { newerIsOut, useNewVersion } from './newVersion';

vi.mock('sonner', () => ({ toast: vi.fn() }));

const serves = (file: string, status = 200) => {
  const page = `<html><head><script type="module" crossorigin src="/assets/${file}"></script></head></html>`;
  const asked = vi.fn(async () => new Response(page, { status }));
  vi.stubGlobal('fetch', asked);
  return asked;
};

let goTo: (place: string) => void;
function Window() {
  const [place, setPlace] = useState('/project/P1');
  goTo = setPlace;
  useNewVersion(place);
  return <p>{place}</p>;
}
const comesBackIntoView = () => document.dispatchEvent(new Event('visibilitychange'));
const reload = vi.fn();

beforeEach(() => {
  const script = document.createElement('script');
  script.type = 'module';
  script.setAttribute('src', '/assets/index-old1.js');
  document.head.append(script);
  vi.stubGlobal('location', { reload });
});
afterEach(() => {
  unmountAll();
  document.head.querySelector('script[src*="index-old1"]')?.remove();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

describe('a window left open', () => {
  it('knows when the server serves a newer release, and never takes a server that is away for one', async () => {
    serves('index-old1.js');
    expect(await newerIsOut()).toBe(false);
    serves('index-new2.js');
    expect(await newerIsOut()).toBe(true);
    serves('index-new2.js', 502);
    expect(await newerIsOut()).toBe(false);
  });

  it('says so, and loads the new release on the way to another page, not under the person', async () => {
    serves('index-new2.js');
    const host = mount(<Window />);
    await vi.waitFor(() => expect(host.textContent).toBe('/project/P1'));
    comesBackIntoView();
    await vi.waitFor(() => expect(toast).toHaveBeenCalledOnce());
    expect(reload).not.toHaveBeenCalled();
    goTo('/');
    await vi.waitFor(() => expect(reload).toHaveBeenCalledOnce());
  });

  it('stays as it is while there is no newer release', async () => {
    const asked = serves('index-old1.js');
    const host = mount(<Window />);
    await vi.waitFor(() => expect(host.textContent).toBe('/project/P1'));
    comesBackIntoView();
    await vi.waitFor(() => expect(asked).toHaveBeenCalledOnce());
    goTo('/');
    await vi.waitFor(() => expect(host.textContent).toBe('/'));
    expect(toast).not.toHaveBeenCalled();
    expect(reload).not.toHaveBeenCalled();
  });
});
