import { apiFetch } from '@mundi/ee';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { UserPlus, X } from 'lucide-react';
import { type ReactNode, useState } from 'react';
import { toast } from 'sonner';
import { Trouble } from '@/components/Trouble';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { dayMonth } from '@/lib/dates';

// "Share": who works on a map gives anyone a map of their own from it, by email. From then on the two maps are separate:
// each person changes, asks on and deletes only theirs, for good (Roger, 2026-12-23: "once it is shared then it's your
// own to deal with"). A colleague has it at once, anybody else when they open Ingabe with that address. The server decides who
// may share and what goes along (src/services/project_people.py, map_copies.py); this only shows its answer.

interface Person {
  user_id: string;
  email: string | null;
  // of someone who still works on this very map, from before each person got their own
  role: 'editor' | 'viewer' | null;
}
export interface ProjectPeople {
  owner: Person;
  people: Person[];
  is_owner: boolean;
  can_share: boolean;
  colleagues: Person[];
  given?: { email: string; since: string }[];
  invited?: { id: number; email: string; until: string; can_withdraw: boolean }[];
}

const day = (iso: string) => dayMonth(new Date(iso));
type Change = { kind: 'share'; email: string; again: boolean } | { kind: 'stop'; userId: string } | { kind: 'withdraw'; id: number };

function send(projectId: string, action: Change): Promise<Response> {
  const base = `/api/projects/${projectId}`;
  if (action.kind === 'stop') return apiFetch(`${base}/people/${action.userId}`, { method: 'DELETE' });
  if (action.kind === 'withdraw') return apiFetch(`${base}/invitations/${action.id}`, { method: 'DELETE' });
  return apiFetch(`${base}/people`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email: action.email, again: action.again }),
  });
}

/** What happened to the person a map was shared with. */
function said(email: string, again: boolean, before: ProjectPeople | undefined, after: ProjectPeople): string {
  const theirs = (p: { email: string }) => p.email === email.toLowerCase();
  if (again) return `${email} has one more map, as this one is now.`;
  if (after.invited?.some(theirs)) return `${email} is invited, and gets their own map when they open Ingabe.`;
  if (before?.given?.some(theirs)) return `${email} has their own map already. “Give again” makes them one more.`;
  return `${email} has their own map now.`;
}

async function readJson(res: Response): Promise<ProjectPeople> {
  const body = await res.json().catch(() => null);
  if (!res.ok) throw new Error(body?.detail ?? 'Something went wrong. Try again.');
  return body as ProjectPeople;
}

/** The Share button and its dialog for one project. */
export function ShareProject({ projectId }: { projectId: string }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button type="button" size="sm" variant="outline" onClick={() => setOpen(true)} className="shrink-0 text-xs" title="Share this map">
        <UserPlus className="h-3.5 w-3.5" />
        Share
      </Button>
      {open && <ShareDialog projectId={projectId} onClose={() => setOpen(false)} />}
    </>
  );
}

function ShareDialog({ projectId, onClose }: { projectId: string; onClose: () => void }) {
  const queryClient = useQueryClient();
  const key = ['project-people', projectId];
  const { data, error, isLoading } = useQuery<ProjectPeople>({
    queryKey: key,
    queryFn: async () => readJson(await apiFetch(`/api/projects/${projectId}/people`)),
  });
  const [email, setEmail] = useState('');

  const change = useMutation({
    mutationFn: async (action: Change) => readJson(await send(projectId, action)),
    onSuccess: (people, action) => {
      if (action.kind === 'share') {
        setEmail('');
        toast(said(action.email, action.again, data, people));
      }
      queryClient.setQueryData(key, people);
    },
    onError: (e) => toast.error((e as Error).message),
  });

  const cross =
    'flex size-11 shrink-0 cursor-pointer items-center justify-center rounded text-gray-400 hover:text-white disabled:opacity-50 pointer-fine:size-9';

  return (
    <Dialog open onOpenChange={(next) => !next && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Share this map</DialogTitle>
          <DialogDescription>
            {data && !data.can_share
              ? 'The people who have this map. You can look at it, not share it.'
              : 'Whoever you share it with gets a map of their own, with the drone maps, photos and files on this one. It is theirs for good: their own chats, questions and edits, and nothing they do changes this one.'}
          </DialogDescription>
        </DialogHeader>

        {isLoading && <p className="text-sm text-gray-400">Loading…</p>}
        {error && <Trouble>{(error as Error).message}</Trouble>}

        {data?.can_share && (
          <form
            className="flex flex-col gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              if (email.trim()) change.mutate({ kind: 'share', email: email.trim(), again: false });
            }}
          >
            <div className="flex flex-col gap-2 sm:flex-row">
              <input
                type="email"
                list="share-colleagues"
                aria-label="Email of the person"
                placeholder="name@example.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                className="min-h-11 min-w-0 flex-1 rounded border border-gray-600 bg-transparent px-2 text-sm pointer-fine:min-h-9"
              />
              <datalist id="share-colleagues">
                {data.colleagues.map((c) => (
                  <option key={c.user_id} value={c.email ?? ''} />
                ))}
              </datalist>
              <Button type="submit" disabled={!email.trim() || change.isPending} className="bg-caramel text-panel hover:bg-caramel-hi">
                {change.isPending ? 'Sharing…' : 'Share'}
              </Button>
            </div>
            <p className="m-0 text-xs text-gray-400">
              Your chats, notes and field names, and what Sage drew, stay with you. None of your other maps are shared.
            </p>
          </form>
        )}

        {data && (
          <ul className="m-0 flex list-none flex-col gap-2 border-t border-gray-700 p-0 pt-4 text-sm" aria-label="Who has this map">
            <Row email={data.owner.email ?? 'Owner'} says="Owner" />
            {data.people.map((p) => (
              <Row
                key={p.user_id}
                email={p.email ?? 'Someone'}
                says={p.role === 'editor' ? 'Works on this same map' : 'Looks at this same map'}
              >
                {data.is_owner && (
                  <button
                    type="button"
                    aria-label={`Stop sharing with ${p.email ?? 'this person'}`}
                    disabled={change.isPending}
                    onClick={() => change.mutate({ kind: 'stop', userId: p.user_id })}
                    className={cross}
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                )}
              </Row>
            ))}
            {(data.given ?? []).map((g) => (
              <Row key={`given-${g.email}`} email={g.email} says={`Has their own map since ${day(g.since)}`}>
                <button
                  type="button"
                  aria-label={`Give ${g.email} one more, as this map is now`}
                  title="One more map for them, as this one is now. The one they have stays."
                  disabled={change.isPending}
                  onClick={() => change.mutate({ kind: 'share', email: g.email, again: true })}
                  className="min-h-11 shrink-0 cursor-pointer rounded border border-gray-600 px-2 text-xs hover:border-gray-400 disabled:opacity-50 pointer-fine:min-h-9"
                >
                  Give again
                </button>
              </Row>
            ))}
            {(data.invited ?? []).map((i) => (
              <Row key={`invited-${i.id}`} email={i.email} says={`Invited, not opened yet · waits until ${day(i.until)}`}>
                {i.can_withdraw && (
                  <button
                    type="button"
                    aria-label={`Withdraw the invitation of ${i.email}`}
                    disabled={change.isPending}
                    onClick={() => change.mutate({ kind: 'withdraw', id: i.id })}
                    className={cross}
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                )}
              </Row>
            ))}
          </ul>
        )}
      </DialogContent>
    </Dialog>
  );
}

function Row({ email, says, children }: { email: string; says: string; children?: ReactNode }) {
  return (
    <li className="flex items-center justify-between gap-2">
      <span className="flex min-w-0 flex-col">
        <span className="truncate">{email}</span>
        <span className="text-xs text-gray-400">{says}</span>
      </span>
      {children}
    </li>
  );
}
