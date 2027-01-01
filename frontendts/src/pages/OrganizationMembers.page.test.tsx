import { toast } from 'sonner';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { copyText } from '@/lib/copyText';
import OrganizationMembers from '@/pages/OrganizationMembers';
import { byButton, byText, click, findButton, findText, mount, unmountAll, unnamedControls } from '@/test/dom';

// The people of a team, as its admin uses the page: invite, send again, change a role, take someone out.
vi.mock('@/components/auth/WorkOSSession', () => {
  const me = { organization: { id: 'org_1', name: 'Hill Farm' } };
  return { useWorkOSSession: () => ({ me }), roleLabel: (role: string | null) => (role === 'admin' ? 'Admin' : 'Member') };
});
vi.mock('sonner', () => ({ toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }) }));
vi.mock('@/lib/copyText', () => ({ copyText: vi.fn() }));

const LINK = 'https://signin.example/invitation/1';
const person = (id: string, name: string, role: string) => ({
  id,
  user_id: `user_${id}`,
  email: `${name.toLowerCase()}@example.rw`,
  name,
  role,
  status: 'active',
  last_sign_in_at: null,
});

/** The server's side of it: who is in the team, who is invited, and every change that was asked for. */
function fakeServer() {
  const team = {
    can_manage: true,
    me: 'user_1',
    roles: ['admin', 'member'],
    members: [person('1', 'Ann', 'admin'), person('2', 'Bob', 'member')],
    invitations: [] as { id: string; email: string; role: string; state: string; created_at: string; expires_at: null; link: string }[],
  };
  const sent: [string, unknown][] = [];
  const answers: { no: string | null } = { no: null }; // set: every change is refused with these words
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: string, init?: RequestInit) => {
      const path = input.replace('/api/auth/organization', '');
      if (!init?.method) return json(team);
      const body = init.body ? JSON.parse(String(init.body)) : undefined;
      sent.push([`${init.method} ${path}`, body]);
      if (answers.no) return json({ detail: answers.no }, 409);
      const id = path.split('/')[2];
      if (path === '/invitations') {
        const created_at = new Date().toISOString();
        team.invitations.push({
          id: 'inv_1',
          email: body.email,
          role: body.role,
          state: 'pending',
          created_at,
          expires_at: null,
          link: LINK,
        });
        return json({ resent: false, link: LINK });
      }
      if (init.method === 'PATCH') for (const m of team.members) if (m.id === id) m.role = body.role;
      if (init.method === 'DELETE') {
        team.members = team.members.filter((m) => m.id !== id);
        team.invitations = team.invitations.filter((i) => i.id !== id);
      }
      return json({});
    }),
  );
  return { sent, answers };
}

function set(el: HTMLInputElement | HTMLSelectElement, value: string) {
  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value')?.set?.call(el, value);
  el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }));
}
const icon = (title: string) => document.querySelector<HTMLButtonElement>(`button[title="${title}"]`) as HTMLButtonElement;
const row = (name: string | RegExp) => byText(name, 'li span.truncate')?.closest('li') as HTMLElement;
const roleOf = (name: string) => row(name).querySelector('select') as HTMLSelectElement;

beforeEach(() => vi.stubGlobal('confirm', vi.fn().mockReturnValue(true)));
afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

it('invites someone in the chosen role, with a message to send them too, sends it again and takes it back', async () => {
  const { sent } = fakeServer();
  mount(<OrganizationMembers />);
  const invite = await findButton('Invite');
  expect(invite.disabled).toBe(true); // nothing typed yet
  set(document.querySelector('form select') as HTMLSelectElement, 'admin');
  set(document.querySelector('input[type="email"]') as HTMLInputElement, ' carine@example.rw ');
  await vi.waitFor(() => expect(invite.disabled).toBe(false));
  click(invite);

  await findText('carine@example.rw', 'li span.truncate');
  expect(sent).toEqual([['POST /invitations', { email: 'carine@example.rw', role: 'admin' }]]);
  expect(toast.success).toHaveBeenLastCalledWith('Invitation sent to carine@example.rw');
  await findText('Invited today, not joined yet');
  await vi.waitFor(() => expect((document.querySelector('input[type="email"]') as HTMLInputElement).value).toBe(''));
  // the same words from the note just shown and from the list
  const message = expect.stringMatching(
    /^Hello, you are invited to Hill Farm .*https:\/\/signin\.example\/invitation\/1.*carine@example\.rw/,
  );
  click(byButton('Copy message') as HTMLButtonElement);
  click(byButton('Message') as HTMLButtonElement);
  expect(vi.mocked(copyText).mock.calls).toEqual([
    [message, 'Message'],
    [message, 'Message'],
  ]);
  click(byButton('Close') as HTMLButtonElement);
  await vi.waitFor(() => expect(byButton('Copy message')).toBeNull());

  click(byButton('Send again') as HTMLButtonElement);
  await vi.waitFor(() => expect(toast.success).toHaveBeenLastCalledWith('Invitation sent again to carine@example.rw'));
  await vi.waitFor(() => expect(icon('Cancel invitation').disabled).toBe(false));
  click(icon('Cancel invitation'));
  await vi.waitFor(() => expect(byText('carine@example.rw', 'li span.truncate')).toBeNull());
  expect(sent.slice(1).map(([what]) => what)).toEqual(['POST /invitations/inv_1/resend', 'DELETE /invitations/inv_1']);
});

it('keeps the address of an invitation that was refused or never arrived, and says why', async () => {
  const { answers } = fakeServer();
  mount(<OrganizationMembers />);
  const invite = await findButton('Invite');
  const address = document.querySelector('input[type="email"]') as HTMLInputElement;
  set(address, 'carine@example.rw');
  await vi.waitFor(() => expect(invite.disabled).toBe(false));
  answers.no = 'That address is in another team.';
  click(invite);
  await vi.waitFor(() => expect(toast.error).toHaveBeenLastCalledWith('That address is in another team.'));
  await vi.waitFor(() => expect(invite.disabled).toBe(false));
  expect(address.value).toBe('carine@example.rw');

  vi.mocked(fetch).mockRejectedValueOnce(new TypeError('Failed to fetch'));
  click(invite);
  await vi.waitFor(() => expect(toast.error).toHaveBeenLastCalledWith('No connection. Try again when it returns.'));
  expect(address.value).toBe('carine@example.rw');
});

it('each choice of a role says whose role it is', async () => {
  fakeServer();
  mount(<OrganizationMembers />);
  await findText('Bob', 'li span.truncate');
  const names = [...document.querySelectorAll('select')].map((choice) => choice.getAttribute('aria-label'));
  expect(names).toEqual(['Role of the person invited', 'Role of Bob']);
  expect(unnamedControls()).toEqual([]);
});

it('changes a role and takes someone out only after a yes, and a refusal is told and changes nothing', async () => {
  const { sent, answers } = fakeServer();
  mount(<OrganizationMembers />);
  await findText('Bob', 'li span.truncate');
  expect(row(/^Ann/).querySelector('select, button')).toBeNull(); // nobody changes or removes themselves
  set(roleOf('Bob'), 'admin');
  await vi.waitFor(() => expect(toast.success).toHaveBeenLastCalledWith('bob@example.rw is now Admin'));
  await vi.waitFor(() => expect(roleOf('Bob').value).toBe('admin'));

  answers.no = 'A team needs at least one admin.';
  await vi.waitFor(() => expect(roleOf('Bob').disabled).toBe(false));
  set(roleOf('Bob'), 'member');
  await vi.waitFor(() => expect(toast.error).toHaveBeenLastCalledWith('A team needs at least one admin.'));
  expect(roleOf('Bob').value).toBe('admin');

  answers.no = null;
  const before = sent.length;
  await vi.waitFor(() => expect(icon('Remove from organization').disabled).toBe(false));
  vi.mocked(window.confirm).mockReturnValueOnce(false);
  click(icon('Remove from organization'));
  expect(window.confirm).toHaveBeenCalledWith('Remove bob@example.rw from Hill Farm?');
  expect(sent).toHaveLength(before);
  click(icon('Remove from organization'));
  await vi.waitFor(() => expect(byText('Bob', 'li span.truncate')).toBeNull());
  expect(sent.at(-1)).toEqual(['DELETE /members/2', undefined]);
});
