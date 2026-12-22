import { apiFetch } from '@mundi/ee';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, expect, it, vi } from 'vitest';
import { useAddFarmRecord } from '@/hooks/useDroneCards';
import { click, findButton, findText, mount, unmountAll } from '@/test/dom';

vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));
afterEach(unmountAll);

function Add() {
  const add = useAddFarmRecord('L1');
  return (
    <>
      <button type="button" onClick={() => add.mutate({ href: '/records', file: new File(['%PDF'], 'report.pdf') })}>
        Add
      </button>
      {add.error && <p>{add.error.message}</p>}
    </>
  );
}

it('a document is sent once per click, though the app sends other failed changes once more', async () => {
  vi.mocked(apiFetch).mockImplementation(async () => new Response(JSON.stringify({ detail: 'This PDF is locked.' }), { status: 400 }));
  const client = new QueryClient({ defaultOptions: { mutations: { retry: 1, retryDelay: 0 } } }); // retry as in App.tsx
  mount(
    <QueryClientProvider client={client}>
      <Add />
    </QueryClientProvider>,
  );
  click(await findButton('Add'));
  await findText('This PDF is locked.');
  expect(apiFetch).toHaveBeenCalledTimes(1);
});
