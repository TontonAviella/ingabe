import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { WorkOSAccountMenu, WorkOSOrgSwitcher, WorkOSRequireAuth, WorkOSSessionProvider } from '@/components/auth/WorkOSSession';
import { byButton, byText, findButton, findText, mount, unmountAll, unnamedControls } from '@/test/dom';

// After a sign-out or a failed sign-in the app stays put (bouncing back to WorkOS would loop or look like nothing
// happened) and offers one way back in.

function show(search: string) {
  window.history.replaceState(null, '', `/${search}`);
  vi.stubGlobal('fetch', () => Promise.resolve(new Response('{}', { status: 401 })));
  mount(
    <WorkOSSessionProvider>
      <WorkOSRequireAuth>
        <p>Your maps</p>
      </WorkOSRequireAuth>
    </WorkOSSessionProvider>,
  );
}

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
  window.history.replaceState(null, '', '/');
});

describe('WorkOSRequireAuth', () => {
  it('after a sign-out, offers to sign in again and nothing else', async () => {
    show('?signed_out=1');
    await findText("You're signed out", 'h1');
    const action = document.querySelector<HTMLAnchorElement>('a[href^="/auth/login"]');
    expect(action?.textContent).toBe('Sign in');
    expect(unnamedControls()).toEqual([]);
    expect(byText('Your maps')).toBeNull();
  });

  it('after a failed sign-in, offers to try again without blaming the person', async () => {
    show('?sign_in_error=1');
    await findText("Sign-in didn't finish", 'h1');
    expect(document.querySelector('a[href^="/auth/login"]')?.textContent).toBe('Try again');
    expect(document.body.textContent).not.toMatch(/server log/);
    expect(unnamedControls()).toEqual([]);
  });
});

describe('a server that does not answer who is signed in', () => {
  it('signs nobody out: the page says so, asks again and opens by itself', async () => {
    window.history.replaceState(null, '', '/');
    let away = true;
    const me = {
      user: { email: 'person@example.com', first_name: null, last_name: null, picture: null },
      organization: null,
      organizations: [],
    };
    vi.stubGlobal('fetch', () => Promise.resolve(away ? new Response('<html></html>', { status: 502 }) : new Response(JSON.stringify(me))));
    mount(
      <WorkOSSessionProvider>
        <WorkOSRequireAuth>
          <p>Your maps</p>
        </WorkOSRequireAuth>
      </WorkOSSessionProvider>,
    );
    await findText(/Ingabe is not answering right now/);
    expect(document.body.textContent).not.toMatch(/signed out/i);
    away = false;
    await vi.waitFor(() => expect(byText('Your maps')).not.toBeNull(), { timeout: 3000 }); // it asks again after a second
  });
});

describe('the team and the account at the foot of the rail', () => {
  const me = (organization: number | null) => ({
    user: { email: 'person@example.com', first_name: 'Aline', last_name: 'Uwase', picture: null },
    organization: organization === null ? null : { id: `org${organization}`, name: `Farm Co ${organization}`, role: 'admin' },
    organizations: [1, 2].map((n) => ({ id: `org${n}`, name: `Farm Co ${n}`, role: n === 1 ? 'admin' : 'member' })),
    is_staff: false,
  });
  const open = (name: string | RegExp) =>
    (byButton(name) as HTMLButtonElement).dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
  const items = () => [...document.querySelectorAll('[role="menuitem"]')].map((item) => item.textContent);

  it('are named under their pictures, and open what their names say', async () => {
    vi.stubGlobal('fetch', () => Promise.resolve(new Response(JSON.stringify(me(1)))));
    mount(
      <MemoryRouter>
        <WorkOSSessionProvider>
          <WorkOSOrgSwitcher />
          <WorkOSAccountMenu>
            <p>Your industry…</p>
          </WorkOSAccountMenu>
        </WorkOSSessionProvider>
      </MemoryRouter>,
    );
    await findButton('Team');
    open('Team');
    await findText('Farm Co 2');
    expect(items()).toEqual(['Farm Co 1Admin', 'Farm Co 2Member', 'Yourself, in no team', 'People of Farm Co 1']);
    unmountAll();
    mount(
      <MemoryRouter>
        <WorkOSSessionProvider>
          <WorkOSAccountMenu>
            <p>Your industry…</p>
          </WorkOSAccountMenu>
        </WorkOSSessionProvider>
      </MemoryRouter>,
    );
    await findButton(/Account$/); // after the initials of the picture
    open(/Account$/);
    await findText('person@example.com');
    expect(byText('Your industry…')).not.toBeNull();
    // the companies page is for Ingabe's own people; who makes Ingabe stands last
    expect(items()).toEqual(['Sign out', `© ${new Date().getFullYear()} Noza Labs`]);
    expect(document.querySelector('[role="menuitem"]:last-child')?.getAttribute('href')).toBe('https://nozalabs.rw');
  });
});
