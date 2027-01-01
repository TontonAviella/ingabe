import { apiFetch } from '@mundi/ee';
import type React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MapDrawerProvider, type useMapDrawer } from '@/components/MapDrawer';
import { SageLive } from '@/components/SageReply';
import VersionVisualization from '@/components/VersionVisualization';
import type { Conversation, MapTreeResponse, SanitizedMessage } from '@/lib/types';
import { allByText, byButton, byText, click, findButton, findText, mount, unmountAll, unnamedControls } from '@/test/dom';

vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));
const fetchMock = vi.mocked(apiFetch);

beforeEach(() => {
  fetchMock.mockImplementation(async () => new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } }));
});
afterEach(() => {
  unmountAll();
  fetchMock.mockReset();
});

const nothing = vi.fn();
const DRAWER = { on: true, active: 'sage', open: nothing, toggle: nothing, close: nothing, slots: {}, setSlot: nothing } as ReturnType<
  typeof useMapDrawer
>;
const inDrawer = (ui: React.ReactElement) => mount(<MapDrawerProvider drawer={DRAWER}>{ui}</MapDrawerProvider>);

const at = (minute: number) => `2026-11-23T10:${String(minute).padStart(2, '0')}:00Z`;
const QUESTION = 'What is the rain forecast for the next 10 days here?';
const ANSWER =
  '**About 42 mm is forecast for the next 10 days.**\n\n- Most of it falls on 26 and 27 November.\n\nSources: Open-Meteo · CHIRPS';
const asked: SanitizedMessage = { id: 1, role: 'user', content: QUESTION, has_tool_calls: false, created_at: at(1) };
const step: SanitizedMessage = {
  id: 2,
  role: 'assistant',
  content: '',
  has_tool_calls: true,
  created_at: at(2),
};
const stepDone: SanitizedMessage = {
  id: 3,
  role: 'tool',
  has_tool_calls: false,
  created_at: at(3),
};
const answered: SanitizedMessage = { id: 4, role: 'assistant', content: ANSWER, has_tool_calls: false, created_at: at(4) };

const tree = (messages: SanitizedMessage[]): MapTreeResponse => ({
  project_id: 'P1',
  tree: [{ map_id: 'M1', messages, fork_reason: null, created_on: at(0), diff_from_previous: null }],
});
const CHAT: Conversation = {
  id: 5,
  project_id: 'P1',
  owner_uuid: 'u',
  title: 'Rain in the next 10 days',
  created_at: at(0),
  updated_at: at(4),
  message_count: 4,
};
const STARTERS = [
  { label: 'Has it rained enough here?', prompt: 'On my drone photo "Hill": how much rain fell here in the last 30 days?' },
  { label: 'What fertilizer does this soil need?', prompt: 'On my drone photo "Hill": which fertilizer would suit the crop?' },
];

function panel(over: Partial<React.ComponentProps<typeof VersionVisualization>> = {}) {
  return (
    <VersionVisualization
      mapTree={tree([asked, step, stepDone, answered])}
      conversationId={5}
      currentMapId="M1"
      conversations={[CHAT]}
      setConversationId={nothing}
      activeActions={[]}
      {...over}
    />
  );
}

// Roger, 2026-12-24: "Sage Chat has to be connected to the Card as well".
describe('a reply read from a question card', () => {
  const card = { layer_id: 'L1', card_id: 'plant_count', plot: 5 };

  it('leads to the card, also when the chat is opened again', async () => {
    const onCard = vi.fn();
    inDrawer(panel({ mapTree: tree([asked, { ...answered, card }]), onCard }));
    click(await findButton('See the whole answer'));
    expect(onCard).toHaveBeenCalledWith(card);
    expect(unnamedControls()).toEqual([]);
  });

  it('is the only one that does', async () => {
    inDrawer(panel({ onCard: vi.fn() }));
    await findText(/42 mm is forecast/);
    expect(byButton('See the whole answer')).toBeNull();
  });
});

// Roger, 2026-11-23: people could not work out how to use Sage, and too much asked for the eye at once.
describe("Sage's side of the drawer, with no chat open", () => {
  it('offers questions to start from, and one tap asks', async () => {
    const onAsk = vi.fn();
    inDrawer(panel({ conversationId: null, starters: STARTERS, onAsk }));
    await findText('What do you want to know?');
    click(await findButton(STARTERS[0].label));
    expect(onAsk).toHaveBeenCalledWith(STARTERS[0].prompt);
  });

  it('lists the recent chats under them, and has no button that does nothing or does what the drawer already does', async () => {
    const setConversationId = vi.fn();
    inDrawer(panel({ conversationId: null, starters: STARTERS, onAsk: nothing, setConversationId, onClose: undefined }));
    click(await findButton(/^Rain in the next 10 days/)); // the row also says how long ago
    expect(setConversationId).toHaveBeenCalledWith(5);
    expect(byButton('New chat')).toBeNull(); // the screen is the new chat
    expect(byButton('Hide chats')).toBeNull(); // the drawer's own close button does it
    expect(document.querySelector('#chat-search')).toBeNull(); // one chat is read at a glance
    expect(unnamedControls()).toEqual([]);
  });

  it('shows the search once the chats are more than a glance', async () => {
    const many = Array.from({ length: 7 }, (_, i) => ({ ...CHAT, id: i + 1, title: `Chat ${i + 1}` }));
    inDrawer(panel({ conversationId: null, conversations: many }));
    await findButton(/^Chat 7/);
    expect(document.querySelector('#chat-search')).not.toBeNull();
  });
  it('finds a chat by its name, and deletes one only after a yes; one that could not be deleted stays and says so', async () => {
    const many = Array.from({ length: 7 }, (_, i) => ({ ...CHAT, id: i + 1, title: i === 6 ? 'title pending' : `Chat ${i + 1}` }));
    inDrawer(panel({ conversationId: null, conversations: many }));
    await findButton(/^Chat 2/);
    const search = document.querySelector('#chat-search') as HTMLInputElement;
    const type = (text: string) => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(search, text);
      search.dispatchEvent(new Event('input', { bubbles: true }));
    };
    type('  new ');
    await vi.waitFor(() => expect(byButton(/^Chat 2/)).toBeNull());
    expect(byButton(/^New chat/)).not.toBeNull(); // one without a name yet is found by what it is called on the screen
    type('chat 2');
    await vi.waitFor(() => expect(byButton(/^New chat/)).toBeNull());

    fetchMock.mockResolvedValue(new Response('{}', { status: 500 }));
    click(await findButton('Delete “Chat 2”'));
    click(await findButton('Cancel'));
    click(await findButton('Delete “Chat 2”'));
    expect(fetchMock).not.toHaveBeenCalled();
    click(await findButton('Delete'));
    await findText('The chat could not be deleted. Try again.');
    expect(byText('Delete “Chat 2”?')).not.toBeNull();
    fetchMock.mockResolvedValue(new Response('{}'));
    click(await findButton('Delete'));
    await vi.waitFor(() => expect(byText('Delete “Chat 2”?')).toBeNull());
    expect(fetchMock.mock.calls).toEqual([
      ['/api/conversations/2', { method: 'DELETE' }],
      ['/api/conversations/2', { method: 'DELETE' }],
    ]);
  });

  it('shows a question asked from here at once, while its chat is being made', async () => {
    const live = (
      <SageLive waiting actions={[{ action_id: 'c', action: 'Creating new conversation...' }]} errors={[]} onDismissError={nothing} />
    );
    inDrawer(
      panel({
        conversationId: null,
        mapTree: tree([]),
        starters: STARTERS,
        onAsk: nothing,
        pendingQuestion: STARTERS[0].label,
        busy: true,
        live,
      }),
    );
    await findText('Sage is working…');
    expect(allByText(STARTERS[0].label)).toHaveLength(1); // the reader's own line, not the button it was
    expect(byButton(STARTERS[0].label)).toBeNull();
    expect(byText('What do you want to know?')).toBeNull();
  });

  it('still says what went wrong when the chats cannot be loaded', async () => {
    const failed = [{ id: 'e1', message: 'No connection. Try again when it returns.', timestamp: new Date() }];
    inDrawer(panel({ conversationsEnabled: false, live: <SageLive actions={[]} errors={failed} onDismissError={nothing} /> }));
    await findText('No connection. Try again when it returns.');
    expect(byText('Your chats could not be loaded. Try again in a moment.')).not.toBeNull();
  });
});

describe("Sage's side of the drawer, with a chat open", () => {
  // Roger, 2026-12-24: "we don't also like that red color that we keep seeing it from Sage responding and we don't even want
  // users to see tools that it is calling".
  it('shows no step Sage took, whether it worked or not, and nothing in red', async () => {
    // as the server sent them before that day: the screen must not show them either
    const failed = { ...step, tool_calls: [{ id: 'c', tagline: 'Read the weather forecast', icon: 'wrench', table: { Days: '10' } }] };
    const failedDone = { ...stepDone, tool_response: { id: 'c', status: 'error' } };
    inDrawer(panel({ mapTree: tree([asked, failed, failedDone, answered]) }));
    await findText('About 42 mm is forecast for the next 10 days.');
    for (const words of ['Read the weather forecast', 'Days']) expect(byText(words)).toBeNull();
    expect(document.querySelector('[class*="text-bad"], [class*="border-bad"]')).toBeNull();
  });

  it('shows the answer once, in the conversation, with its sources as chips and the question of whether it was right', async () => {
    inDrawer(panel());
    await findText('About 42 mm is forecast for the next 10 days.');
    expect(allByText('About 42 mm is forecast for the next 10 days.')).toHaveLength(1);
    expect(byText(QUESTION)).not.toBeNull();
    expect(byText('Open-Meteo')).not.toBeNull();
    expect(byText('CHIRPS')).not.toBeNull();
    expect(byText(/Sources: Open-Meteo/)).toBeNull(); // not also as a line of the answer
    expect(allByText('Was this answer right?')).toHaveLength(1);
    expect(byText('Created the map')).toBeNull(); // where every chat starts, not something that happened in this one
    expect(byButton('Hide chats')).toBeNull();
    expect(unnamedControls()).toEqual([]);
  });

  it('shows a question at once, before the conversation holds it, and then only once', async () => {
    const next = 'And the 10 days after that?';
    inDrawer(panel({ pendingQuestion: next, busy: true }));
    await findText(next);
    expect(byText('Was this answer right?')).toBeNull(); // Sage is at work on the next question
    unmountAll();
    // the conversation holds it now: the map screen stops passing it (lib/sagePending.ts)
    const later: SanitizedMessage = { id: 5, role: 'user', content: next, has_tool_calls: false, created_at: at(5) };
    inDrawer(panel({ pendingQuestion: null, busy: true, mapTree: tree([asked, step, stepDone, answered, later]) }));
    await findText(next);
    expect(allByText(next)).toHaveLength(1);
  });

  it('does not ask whether words said on the way to a step were right', async () => {
    const onTheWay: SanitizedMessage = { ...step, id: 6, content: 'Let me read the forecast.' };
    inDrawer(panel({ mapTree: tree([asked, onTheWay]) }));
    await findText('Let me read the forecast.');
    expect(byText('Was this answer right?')).toBeNull();
  });

  it('says on one line at the end that Sage is at work, never with which tool, and what went wrong', async () => {
    const actions = [
      { action_id: 'a', action: 'Sending message to Sage...' },
      { action_id: 'b', action: 'Reading the weather forecast' },
    ];
    const live = <SageLive waiting actions={actions} errors={[]} onDismissError={nothing} />;
    inDrawer(panel({ mapTree: tree([asked]), busy: true, live }));
    await findText('Sage is working…');
    expect(allByText('Sage is working…')).toHaveLength(1);
    expect(byText('Reading the weather forecast')).toBeNull();
    expect(byText('Sending message to Sage...')).toBeNull();
    unmountAll();

    const onDismissError = vi.fn();
    const failed = [{ id: 'e1', message: 'Sage could not be reached. Try again.', timestamp: new Date() }];
    inDrawer(panel({ mapTree: tree([asked]), live: <SageLive waiting actions={[]} errors={failed} onDismissError={onDismissError} /> }));
    await findText('Sage could not be reached. Try again.');
    expect(byText('Sage is working…')).toBeNull(); // an error ends the wait
    expect(document.querySelector('[class*="-bad"]')).toBeNull();
    click(byButton('Dismiss') as HTMLButtonElement);
    expect(onDismissError).toHaveBeenCalledWith('e1');
  });

  it('shows nothing live once the answer is in the conversation', async () => {
    const host = mount(<SageLive waiting={false} actions={[]} errors={[]} onDismissError={nothing} />);
    expect(host.textContent).toBe('');
  });
});

describe('the chats panel where the drawer is off (the old placing)', () => {
  it('is as it was: its own hide button, the working line, and no rating (the answer card asks)', async () => {
    const onClose = vi.fn();
    mount(panel({ onClose, activeActions: [{ action_id: 'a', action: 'x' } as never], starters: STARTERS, onAsk: nothing }));
    await findText('About 42 mm is forecast for the next 10 days.');
    expect(byText('Sage is working…')).not.toBeNull();
    expect(byText('Was this answer right?')).toBeNull();
    click(byButton('Hide chats') as HTMLButtonElement);
    expect(onClose).toHaveBeenCalled();
  });

  it('goes back to the chats, and unfolds what changed on the map', async () => {
    const setConversationId = vi.fn();
    const change = (n: number) => ({
      map_id: `C${n}`,
      messages: [],
      fork_reason: n === 2 ? ('ai_edit' as const) : ('user_edit' as const),
      created_on: at(n),
      diff_from_previous: null,
    });
    const mapTree = { ...tree([asked, answered]), tree: [...tree([asked, answered]).tree, change(1), change(2), change(3)] };
    mount(panel({ mapTree, setConversationId }));
    click(await findButton('All chats'));
    click(await findButton('New chat'));
    expect(setConversationId.mock.calls).toEqual([[null], [null]]);
    unmountAll();

    mount(panel({ mapTree, setConversationId, conversationId: null }));
    const changes = await findButton(/^Changes to this map/);
    expect(changes.getAttribute('aria-expanded')).toBe('false');
    click(changes);
    await vi.waitFor(() => expect(changes.getAttribute('aria-expanded')).toBe('true'));
    expect(allByText(/· Sage$/)).not.toEqual([]); // who changed it is said
    click(await findButton(/^New chat/));
    expect(setConversationId).toHaveBeenCalledTimes(3);
  });
});
