import { Building, Building2, Check, Loader2, LogOut, Share2, User, Users } from 'lucide-react';
import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { toast } from 'sonner';
import { IngabeIcon } from '@/components/Brand';
import { NoAnswerYet } from '@/components/NoAnswerYet';
import { railItem, WIDE_PX } from '@/components/Rail';
import { Button } from '@/components/ui/button';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { askAgainIn } from '@/lib/serverAway';

// WorkOS sign-in, server-side: the session lives in an HTTP-only cookie set by
// the backend (/auth/callback). The app only asks /api/auth/me who is signed in
// and sends people to /auth/login when they are not.

export interface WorkOSOrganization {
  id: string;
  name: string;
  role: string | null;
}

export interface WorkOSMe {
  user: { email: string | null; first_name: string | null; last_name: string | null; picture: string | null };
  organization: WorkOSOrganization | null;
  organizations: WorkOSOrganization[];
  is_staff?: boolean;
  is_owner?: boolean;
}

type Status = 'loading' | 'signedIn' | 'signedOut';

interface SessionValue {
  status: Status;
  /** still 'loading' because the server did not answer; it is asked again until it does */
  noAnswer: boolean;
  me: WorkOSMe | null;
  switchOrganization: (organizationId: string | null) => Promise<void>;
}

const SessionContext = createContext<SessionValue>({
  status: 'loading',
  noAnswer: false,
  me: null,
  switchOrganization: async () => undefined,
});

export const SIGNED_OUT_EVENT = 'mundi:signed-out';

/** Set by /auth/callback when WorkOS sent the user back but the session could not be created. */
const SIGN_IN_ERROR_PARAM = 'sign_in_error';
/** Set by /auth/logout. */
const SIGNED_OUT_PARAM = 'signed_out';

function currentPathWithoutError(): string {
  const params = new URLSearchParams(window.location.search);
  params.delete(SIGN_IN_ERROR_PARAM);
  params.delete(SIGNED_OUT_PARAM);
  const query = params.toString();
  return window.location.pathname + (query ? `?${query}` : '');
}

/**
 * The server's sign-in route. Unless `confirmed`, a browser that has never signed in is first shown Ingabe's own
 * step (/sign-in), which says codes go only to invited addresses; that step's button passes `confirmed`.
 */
export function signInUrl(returnTo = currentPathWithoutError(), opts: { confirmed?: boolean } = {}): string {
  return `/auth/login?return_to=${encodeURIComponent(returnTo)}${opts.confirmed ? '&confirmed=1' : ''}`;
}

export function WorkOSSessionProvider({ children }: React.PropsWithChildren) {
  const [status, setStatus] = useState<Status>('loading');
  const [noAnswer, setNoAnswer] = useState(false);
  const next = useRef<number | undefined>(undefined);
  const tries = useRef(0);
  const [me, setMe] = useState<WorkOSMe | null>(null);

  const load = useCallback(async () => {
    try {
      const res = await fetch('/api/auth/me', { credentials: 'same-origin' });
      if (res.status === 401) {
        setMe(null);
        setStatus('signedOut');
        setNoAnswer(false);
        return;
      }
      if (!res.ok) throw new Error(`auth/me ${res.status}`);
      setMe(await res.json());
      setStatus('signedIn');
      setNoAnswer(false);
    } catch (err) {
      console.warn('[Auth] Could not check the session:', err);
      // Only the server's own 401 says that somebody is signed out. No answer says nothing: ask again.
      setNoAnswer(true);
      next.current = window.setTimeout(load, askAgainIn(tries.current++));
    }
  }, []);

  useEffect(() => {
    load();
    const onSignedOut = () => setStatus('signedOut');
    window.addEventListener(SIGNED_OUT_EVENT, onSignedOut);
    return () => {
      window.clearTimeout(next.current);
      window.removeEventListener(SIGNED_OUT_EVENT, onSignedOut);
    };
  }, [load]);

  const switchOrganization = useCallback(async (organizationId: string | null) => {
    const res = await fetch('/api/auth/organization', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ organization_id: organizationId }),
    });
    if (!res.ok) throw new Error(`Could not switch organization (${res.status})`);
    // Everything on screen was loaded for the previous organization: start fresh.
    window.location.assign('/');
  }, []);

  const value = useMemo(() => ({ status, noAnswer, me, switchOrganization }), [status, noAnswer, me, switchOrganization]);
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useWorkOSSession(): SessionValue {
  return useContext(SessionContext);
}

export function WorkOSRequireAuth({ children }: React.PropsWithChildren) {
  const { status, noAnswer } = useWorkOSSession();
  // After a failed callback or a sign-out, never bounce straight back to WorkOS:
  // after a failure it would loop, after a sign-out it would look like nothing happened.
  const params = new URLSearchParams(window.location.search);
  const notice = params.has(SIGN_IN_ERROR_PARAM) ? 'failed' : params.has(SIGNED_OUT_PARAM) ? 'signedOut' : null;
  useEffect(() => {
    if (status === 'signedOut' && !notice) window.location.assign(signInUrl());
    // Signed in after all: drop the stale notice from the address bar.
    if (status === 'signedIn' && notice) window.history.replaceState(null, '', currentPathWithoutError());
  }, [status, notice]);
  if (status === 'signedIn') return <>{children}</>;
  if (status === 'signedOut' && notice) {
    // Why a sign-in failed is in the server log; the person only needs to try again.
    const text =
      notice === 'failed' ? { title: "Sign-in didn't finish", action: 'Try again' } : { title: "You're signed out", action: 'Sign in' };
    return (
      <div className="flex min-h-screen items-center justify-center bg-canvas p-4">
        <div className="w-full max-w-sm rounded-xl border border-line bg-panel p-6 text-center text-fg">
          <IngabeIcon className="mx-auto mb-4 h-10 w-10" />
          <h1 className="font-medium">{text.title}</h1>
          <Button asChild className="mt-4">
            {/* They already passed Ingabe's invitation step to get here: straight to WorkOS. */}
            <a href={signInUrl('/', { confirmed: true })}>{text.action}</a>
          </Button>
        </div>
      </div>
    );
  }
  return <NoAnswerYet what={status === 'loading' ? 'Checking your session' : 'Opening sign-in'} away={noAnswer} />;
}

function displayName(me: WorkOSMe): string {
  const name = [me.user.first_name, me.user.last_name].filter(Boolean).join(' ');
  return name || me.user.email || 'Signed in';
}

function initials(me: WorkOSMe): string {
  const parts = [me.user.first_name, me.user.last_name].filter(Boolean) as string[];
  if (parts.length)
    return parts
      .map((p) => p[0])
      .join('')
      .slice(0, 2)
      .toUpperCase();
  return (me.user.email ?? '?')[0].toUpperCase();
}

function Avatar({ me, size = 'h-8 w-8' }: { me: WorkOSMe; size?: string }) {
  // Initials whenever there is no picture or it fails to load, never a broken image.
  const [failed, setFailed] = useState(false);
  return me.user.picture && !failed ? (
    <img
      src={me.user.picture}
      alt=""
      className={`${size} rounded-full object-cover`}
      referrerPolicy="no-referrer"
      onError={() => setFailed(true)}
    />
  ) : (
    <span
      aria-hidden="true"
      className={`${size} inline-flex items-center justify-center rounded-full bg-caramel text-[10px] font-semibold text-canvas`}
    >
      {initials(me)}
    </span>
  );
}

const ROLE_LABEL: Record<string, string> = { admin: 'Admin', owner: 'Owner', member: 'Member' };

export function roleLabel(role: string | null | undefined): string {
  return role ? (ROLE_LABEL[role] ?? role.charAt(0).toUpperCase() + role.slice(1)) : 'Member';
}

// A menu opens beside the rail on a wide screen and above it on a phone.
const menuSide = () => (window.innerWidth >= WIDE_PX ? 'right' : 'top');

/** The team you work in: switch to another, or see its people. Hidden for users who belong to none. */
export function WorkOSOrgSwitcher() {
  const { status, me, switchOrganization } = useWorkOSSession();
  const [switching, setSwitching] = useState(false);
  if (status !== 'signedIn' || !me || me.organizations.length === 0) return null;
  const current = me.organization;

  const pick = async (id: string | null) => {
    if (id === (current?.id ?? null)) return;
    setSwitching(true);
    try {
      await switchOrganization(id);
    } catch (err) {
      console.warn(err);
      setSwitching(false);
      toast.error("Couldn't change team. Try again.");
    }
  };

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          title={current ? `${current.name} (${roleLabel(current.role)})` : 'Choose a team'}
          className={railItem(false)}
        >
          {switching ? <Loader2 className="size-5 animate-spin" aria-hidden="true" /> : <Users className="size-5" aria-hidden="true" />}
          Team
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent side={menuSide()} align="end" className="w-64">
        <DropdownMenuLabel className="text-xs font-normal text-muted-foreground">Work as</DropdownMenuLabel>
        {me.organizations.map((org) => (
          <DropdownMenuItem key={org.id} onSelect={() => pick(org.id)} className="cursor-pointer">
            <Building2 className="mr-2 h-4 w-4" />
            <span className="min-w-0 flex-1">
              <span className="block truncate">{org.name}</span>
              <span className="block text-xs text-muted-foreground">{roleLabel(org.role)}</span>
            </span>
            {org.id === current?.id && <Check className="ml-2 h-4 w-4" />}
          </DropdownMenuItem>
        ))}
        <DropdownMenuItem onSelect={() => pick(null)} className="cursor-pointer">
          <User className="mr-2 h-4 w-4" />
          <span className="flex-1">Yourself, in no team</span>
          {!current && <Check className="ml-2 h-4 w-4" />}
        </DropdownMenuItem>
        {current && (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuItem asChild className="cursor-pointer">
              <Link to="/settings/organization">
                <Users className="mr-2 h-4 w-4" />
                People of {current.name}
              </Link>
            </DropdownMenuItem>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** Who is signed in, and the way out; `children`: what else is theirs to choose. */
export function WorkOSAccountMenu({ children }: React.PropsWithChildren) {
  const { status, me } = useWorkOSSession();
  if (status !== 'signedIn' || !me) return null;

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button type="button" title={displayName(me)} className={railItem(false)}>
          <Avatar me={me} size="size-6" />
          Account
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent side={menuSide()} align="end" className="w-60">
        <DropdownMenuLabel>
          <span className="block truncate">{displayName(me)}</span>
          {me.user.email && <span className="block truncate text-xs font-normal text-muted-foreground">{me.user.email}</span>}
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        {children}
        {me.is_staff && (
          <DropdownMenuItem asChild className="cursor-pointer">
            <Link to="/admin/companies">
              <Building className="mr-2 h-4 w-4" />
              Companies
            </Link>
          </DropdownMenuItem>
        )}
        {me.is_owner && (
          <DropdownMenuItem asChild className="cursor-pointer">
            <Link to="/admin/sharing">
              <Share2 className="mr-2 h-4 w-4" />
              Sharing
            </Link>
          </DropdownMenuItem>
        )}
        <DropdownMenuItem asChild className="cursor-pointer">
          <a href="/auth/logout">
            <LogOut className="mr-2 h-4 w-4" />
            Sign out
          </a>
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem asChild className="cursor-pointer text-xs text-muted-foreground">
          <a href={import.meta.env.VITE_NOZA_SITE_URL || 'https://nozalabs.rw'}>© {new Date().getFullYear()} Noza Labs</a>
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
