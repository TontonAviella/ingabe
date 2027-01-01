import { fetchMaybeAuth } from '@mundi/ee';
import { toast } from 'sonner';
import { afterEach, expect, it, vi } from 'vitest';
import UploadDocument from '@/components/UploadDocument';
import { byButton, byText, click, findButton, findBy, findText, mount, unmountAll } from '@/test/dom';

vi.mock('@mundi/ee', () => ({ fetchMaybeAuth: vi.fn() }));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
const send = vi.mocked(fetchMaybeAuth);

afterEach(() => {
  unmountAll();
  send.mockReset();
  vi.mocked(toast.success).mockClear();
  vi.mocked(toast.error).mockClear();
  vi.restoreAllMocks();
});

const field = () => findBy(() => document.querySelector<HTMLInputElement>('input[type="file"]'), 'the file field');
async function choose(file: File) {
  const input = await field();
  Object.defineProperty(input, 'files', { value: [file], configurable: true });
  input.dispatchEvent(new Event('change', { bubbles: true }));
}
const file = (name: string, size = 2048) => {
  const made = new File(['x'], name);
  Object.defineProperty(made, 'size', { value: size });
  return made;
};

it('says in plain words why a file cannot be taken, and sends none of them', async () => {
  mount(<UploadDocument isOpen onClose={vi.fn()} projectId="P1" />);
  const cases: [File, RegExp][] = [
    [file('field.zip'), /^Sage cannot read \.zip files\. Choose a PDF, Word/],
    [file('notes'), /^Ingabe cannot tell what kind of file this is\./],
    [file('book.pdf', 60 * 1024 * 1024), /^This file is 60\.0 MB; the most Sage can take is 50 MB\.$/],
    [file('empty.csv', 0), /^This file is empty\.$/],
  ];
  for (const [bad, words] of cases) {
    await choose(bad);
    await findText(words);
    expect(byButton('Add')).toBeDisabled();
  }
  expect(send).not.toHaveBeenCalled();
});

it('keeps the file when the server refuses it, says why, and adds it on the next try', async () => {
  const onClose = vi.fn();
  mount(<UploadDocument isOpen onClose={onClose} projectId="P1" />);
  const zone = await findBy(() => document.querySelector<HTMLElement>('[role="button"]'), 'the place to drop a file');
  const opened = vi.fn();
  (await field()).addEventListener('click', opened); // the browser opens its file picker on this
  click(zone);
  zone.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
  const space = new KeyboardEvent('keydown', { key: ' ', bubbles: true, cancelable: true });
  zone.dispatchEvent(space);
  expect(space.defaultPrevented).toBe(true); // or the page would scroll
  expect(opened).toHaveBeenCalledTimes(3);

  const drop = new Event('drop', { bubbles: true, cancelable: true });
  Object.defineProperty(drop, 'dataTransfer', { value: { files: [file('Soil report.PDF')] } });
  zone.dispatchEvent(drop);
  expect(drop.defaultPrevented).toBe(true); // or the browser would leave the map and open the file
  await findText('Soil report.PDF');
  expect(byText('2 KB')).not.toBeNull();

  send.mockResolvedValueOnce(new Response(JSON.stringify({ detail: 'Sage found no words in this file.' }), { status: 422 }));
  click(await findButton('Add'));
  await findText('Sage found no words in this file.');
  send.mockResolvedValueOnce(new Response('<html></html>', { status: 502 }));
  click(await findButton('Add'));
  await findText('The server is not answering right now (502). Try again in a moment.');
  expect(byText('Soil report.PDF')).not.toBeNull();
  expect(onClose).not.toHaveBeenCalled();

  const limit = vi.spyOn(AbortSignal, 'timeout');
  send.mockResolvedValueOnce(new Response(JSON.stringify({ title: 'Soil report' })));
  click(await findButton('Add'));
  await vi.waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  expect(vi.mocked(toast.success).mock.calls).toEqual([['Sage can use “Soil report” now.']]);
  const [url, init] = send.mock.calls[2];
  expect(url).toBe('/api/projects/P1/upload-document');
  expect(((init?.body as FormData).get('file') as File).name).toBe('Soil report.PDF');
  // a large file from a field takes longer than the 30 seconds of other requests
  expect(limit.mock.calls).toEqual([[600_000]]);
  expect(init?.signal).toBe(limit.mock.results[0].value);
});

it('an answer that comes after the window was closed is told beside it, and leaves the next choice alone', async () => {
  const answers: ((answer: Response) => void)[] = [];
  send.mockImplementation(() => new Promise((done) => answers.push(done)));
  const onClose = vi.fn();
  mount(<UploadDocument isOpen onClose={onClose} projectId="P1" />); // the list keeps it there, closed or open
  for (const name of ['First.pdf', 'Second.pdf']) {
    await choose(file(name));
    click(await findButton('Add'));
    await findButton(/Adding/);
    click(await findButton('Close'));
    await findText('Choose a file, or drop it here');
  }
  await choose(file('Third.pdf'));
  await findText('Third.pdf');
  expect(onClose).toHaveBeenCalledTimes(2);

  answers[0](new Response(JSON.stringify({ detail: 'Sage found no words in this file.' }), { status: 422 }));
  await vi.waitFor(() => expect(toast.error).toHaveBeenCalledWith('First.pdf: Sage found no words in this file.'));
  answers[1](new Response(JSON.stringify({ title: 'Second' })));
  await vi.waitFor(() => expect(toast.success).toHaveBeenCalledWith('Sage can use “Second” now.'));
  expect(byText('Sage found no words in this file.')).toBeNull();
  expect(byText('Third.pdf')).not.toBeNull();
  expect(onClose).toHaveBeenCalledTimes(2);
});
