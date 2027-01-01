import { apiFetch } from '@mundi/ee';
import { afterEach, expect, it, vi } from 'vitest';
import { SageAnswerHere, type SageLink, SageReply } from '@/components/SageReply';
import { byButton, byText, click, findButton, findText, mount, unmountAll } from '@/test/dom';

vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));
const fetchMock = vi.mocked(apiFetch);

afterEach(() => {
  unmountAll();
  fetchMock.mockReset();
  vi.restoreAllMocks();
});

const say = (text: string) => {
  const box = document.querySelector('textarea') as HTMLTextAreaElement;
  Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')?.set?.call(box, text);
  box.dispatchEvent(new Event('input', { bubbles: true }));
};

it('what was wrong with an answer is kept until it is saved', async () => {
  fetchMock.mockResolvedValueOnce(new Response('{}', { status: 502 })).mockResolvedValueOnce(new Response('{}'));
  const sage: SageLink = { mapId: 'M1', reply: 'It is maize.', replyMessageId: 8, waiting: false, actions: [], errors: [], send: vi.fn() };
  mount(<SageAnswerHere sage={sage} since={7} />);
  const wrong = await findButton('No, this answer was wrong');
  await vi.waitFor(() => {
    click(wrong);
    expect(byButton('Send')).not.toBeNull();
  });
  say('  It is sorghum. ');
  click(await findButton('Send'));
  await findText('Not saved. Try again.');
  expect(document.querySelector('textarea')?.value).toBe('  It is sorghum. ');
  click(await findButton('Send'));
  await findText('Thanks. Ingabe will look at this answer and the steps Sage took.');
  const body = JSON.stringify({ rating: 'down', comment: 'It is sorghum.' });
  expect(fetchMock.mock.calls.map(([url, init]) => [url, init?.body])).toEqual([
    ['/api/maps/M1/messages/8/rating', body],
    ['/api/maps/M1/messages/8/rating', body],
  ]);
});

it('Sage is not said to work on a question that could not be finished', async () => {
  const sage: SageLink = { mapId: 'M1', reply: undefined, waiting: false, actions: [], errors: [], send: vi.fn() };
  const failed = { ...sage, errors: [{ id: 'e1', message: 'Sage could not finish.', timestamp: new Date() }] };
  mount(<SageAnswerHere sage={sage} since={7} />);
  await findText('working…');
  unmountAll();
  mount(<SageAnswerHere sage={failed} since={7} />);
  await findText('Sage could not finish.');
  expect(byText('working…')).toBeNull();
});

it('a long answer opens and folds, is closed, and the next one shows again; an error can be put away', async () => {
  vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(900); // longer than the card
  const onDismissError = vi.fn();
  const card = (reply: string, errors: React.ComponentProps<typeof SageReply>['errors'] = []) => (
    <SageReply
      mapId="M1"
      reply={reply}
      actions={[]}
      errors={errors}
      cancelling={false}
      onCancel={vi.fn()}
      onDismissError={onDismissError}
    />
  );
  mount(card('It is maize.'));
  click(await findButton('Show all'));
  click(await findButton('Show less'));
  await findButton('Show all');
  click(await findButton('Close the answer'));
  await vi.waitFor(() => expect(byText('It is maize.')).toBeNull());
  unmountAll();

  mount(card('It is beans.', [{ id: 'e1', message: 'Sage could not finish.', timestamp: new Date() }]));
  await findText('Sage could not finish.');
  expect(byButton('Stop')).toBeNull(); // nothing is at work
  click(await findButton('Dismiss'));
  expect(onDismissError).toHaveBeenCalledWith('e1');
});
