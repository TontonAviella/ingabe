import { afterEach, describe, expect, it } from 'vitest';
import { usePersistedState } from '@/lib/usePersistedState';
import { byText, mount, unmountAll } from '@/test/dom';

function Chat({ project }: { project: string }) {
  const [id] = usePersistedState<number | null>('conversationId', [project], null);
  return <p>{id === null ? 'no chat' : `chat ${id}`}</p>;
}

afterEach(() => {
  unmountAll();
  sessionStorage.clear();
});

describe('a choice kept in the browser', () => {
  it('comes back as it was kept', () => {
    sessionStorage.setItem('conversationId:P1', '7');
    mount(<Chat project="P1" />);
    return expect.poll(() => byText('chat 7')).not.toBeNull();
  });

  // 22 Dec 2026: "undefined" was kept once, and from then on the map page showed only "Something went wrong"
  it('that cannot be read back is forgotten, and the page opens', async () => {
    sessionStorage.setItem('conversationId:P1', 'undefined');
    mount(<Chat project="P1" />);
    await expect.poll(() => byText('no chat')).not.toBeNull();
    expect(sessionStorage.getItem('conversationId:P1')).not.toBe('undefined');
  });
});
