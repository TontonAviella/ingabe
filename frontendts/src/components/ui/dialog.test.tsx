import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog';
import { byButton, byText, click, findButton, findText, mount, unmountAll } from '@/test/dom';

afterEach(unmountAll);

/** A layer's menu and the table it opens. In a browser the menu fades out: its entry still has the focus when the window
 * opens, and is gone when it closes. (Our own menu does not fade here, without a stylesheet, so this one stands in for it.) */
function Layer() {
  const [open, setOpen] = useState(false);
  const [menu, setMenu] = useState(true);
  return (
    <>
      <button type="button" id="options">
        Options
      </button>
      {menu && (
        <div role="menu" aria-labelledby="options">
          <button
            type="button"
            onClick={() => {
              setOpen(true);
              setTimeout(() => setMenu(false), 20);
            }}
          >
            Open its table
          </button>
        </div>
      )}
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogTitle>The table</DialogTitle>
          <DialogDescription>Its rows</DialogDescription>
        </DialogContent>
      </Dialog>
    </>
  );
}

describe('a window', () => {
  it('picked from a menu goes back to the button of that menu', async () => {
    mount(<Layer />);
    const entry = await findButton('Open its table');
    entry.focus();
    click(entry);
    await findText('The table');
    await vi.waitFor(() => expect(byButton('Open its table')).toBeNull());
    click(await findButton('Close'));
    await vi.waitFor(() => expect(byText('The table')).toBeNull());
    await vi.waitFor(() => expect(document.activeElement).toBe(byButton('Options')));
  });
});
