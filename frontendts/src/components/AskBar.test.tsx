import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AskBar } from '@/components/AskBar';
import { byButton, findButton, mount, unmountAll, unnamedControls } from '@/test/dom';

afterEach(unmountAll);

const slot = vi.fn();

function type(text: string) {
  const box = document.querySelector('input') as HTMLInputElement;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(box, text);
  box.dispatchEvent(new Event('input', { bubbles: true }));
}

function Box({ onAsk }: { onAsk: (question: string) => void }) {
  const [value, setValue] = useState('');
  return <AskBar placeholder="Ask about this photo" value={value} onChange={setValue} onAsk={onAsk} slot={slot} drawerOpen={false} />;
}

describe('the question box', () => {
  it('asks what was typed, without the spaces around it, and nothing while it is empty', async () => {
    const onAsk = vi.fn();
    mount(<Box onAsk={onAsk} />);
    const ask = await findButton('Ask');
    expect(ask.disabled).toBe(true);
    expect(unnamedControls()).toEqual([]);
    expect(document.querySelector('input')?.getAttribute('aria-label')).toBe('Ask about this photo'); // as it reads on the screen
    type('   ');
    document.querySelector('form')?.requestSubmit();
    expect(onAsk).not.toHaveBeenCalled();
    type('  how dry is the soil?  ');
    await expect.poll(() => byButton('Ask')?.disabled).toBe(false);
    byButton('Ask')?.click();
    expect(onAsk).toHaveBeenCalledExactlyOnceWith('how dry is the soil?');
  });
});
