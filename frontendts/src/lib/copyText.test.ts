import { toast } from 'sonner';
import { afterEach, expect, it, vi } from 'vitest';
import { copyText } from '@/lib/copyText';

afterEach(() => vi.restoreAllMocks());

it('says that it was copied, or what to do when the browser refuses', async () => {
  const writeText = vi.fn().mockResolvedValueOnce(undefined).mockRejectedValueOnce(new DOMException('no', 'NotAllowedError'));
  vi.stubGlobal('navigator', { clipboard: { writeText } });
  const good = vi.spyOn(toast, 'success');
  const bad = vi.spyOn(toast, 'error');
  await copyText('org_1', 'WorkOS id');
  await copyText('org_1', 'WorkOS id');
  expect(good.mock.calls).toEqual([['WorkOS id copied']]);
  expect(bad).toHaveBeenCalledOnce();
  vi.unstubAllGlobals();
});
