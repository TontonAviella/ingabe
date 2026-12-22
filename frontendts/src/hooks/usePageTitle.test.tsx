import { afterEach, expect, it, vi } from 'vitest';
import { usePageTitle } from '@/hooks/usePageTitle';
import { mount, unmountAll } from '@/test/dom';

const Page = ({ called }: { called?: string }) => {
  usePageTitle(called);
  return null;
};

afterEach(unmountAll);

it('tells one page from another in the tab, the history and to a screen reader', async () => {
  mount(<Page called="Hillside farm" />);
  await vi.waitFor(() => expect(document.title).toBe('Hillside farm · Ingabe'));
  unmountAll();
  await vi.waitFor(() => expect(document.title).toBe('Ingabe · Noza Labs')); // no page keeps the name of the one before
  mount(<Page called="Sign in to Ingabe" />);
  await vi.waitFor(() => expect(document.title).toBe('Sign in to Ingabe'));
});
