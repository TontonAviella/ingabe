import { afterEach, expect, it, vi } from 'vitest';
import { AskSageBox } from '@/components/AskSageBox';
import { click, findButton, mount, unmountAll } from '@/test/dom';

afterEach(unmountAll);

it("asking a question of somebody else's leaves your own half-written one; sending yours empties the box", async () => {
  const onAsk = vi.fn();
  mount(<AskSageBox othersAsked={['Is the fence whole?']} onAsk={onAsk} />);
  const others = await findButton('Is the fence whole?');
  const box = document.querySelector('input') as HTMLInputElement;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(box, 'How many trees ');
  box.dispatchEvent(new Event('input', { bubbles: true }));
  click(others);
  await new Promise((done) => setTimeout(done, 20));
  expect(box.value).toBe('How many trees ');
  click(await findButton('Ask Sage'));
  await vi.waitFor(() => expect(box.value).toBe(''));
  expect(onAsk.mock.calls).toEqual([['Is the fence whole?'], ['How many trees']]);
});
