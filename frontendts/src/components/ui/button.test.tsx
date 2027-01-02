import { afterEach, describe, expect, it } from 'vitest';
import { Button } from '@/components/ui/button';
import { findButton, mount, unmountAll } from '@/test/dom';

afterEach(unmountAll);

describe('the shared button', () => {
  it('is 44 px tall under a finger and 36 px with a mouse, whatever its size', async () => {
    for (const size of ['default', 'sm', 'lg', 'icon'] as const) {
      mount(<Button size={size}>Go</Button>);
      const { classList } = await findButton('Go');
      expect(
        [...classList].filter((name) => /^(pointer-fine:)?(min-)?(h|size)-/.test(name)),
        size,
      ).toEqual(['min-h-11', 'pointer-fine:min-h-9']);
      unmountAll();
    }
  });
});
