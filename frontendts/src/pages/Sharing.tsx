import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { useWorkOSSession } from '@/components/auth/WorkOSSession';
import { TroubleBox } from '@/components/Trouble';
import { usePageTitle } from '@/hooks/usePageTitle';
import { dayAndTime, dayMonth } from '@/lib/dates';
import { refusedWithoutWords } from '@/lib/mapLoadError';

// The owner of Ingabe sees every map that was shared, at once: who, to whom, when, which map, where it is and what went
// along, and what came of it (Roger, 2026-12-23): the record of src/services/sharing_record.py. Above it the owner decides,
// person by person, how many questions a day each may ask Sage (src/services/allowances.py) and, for somebody without a
// company, which industries are open to them (src/services/industry.py; Roger, 2026-12-24).

interface Shared {
  at: string | null; // null: shared before anybody wrote down when
  got_at: string | null;
  until: string | null;
  from: string | null;
  to: string | null;
  map: string | null;
  place: string | null;
  gave: string[];
  now: 'has' | 'deleted' | 'waiting' | 'lapsed' | 'withdrawn' | 'same_map';
  passed_on: boolean;
  new_person: boolean;
}

const LOOK: Record<Shared['now'], string> = {
  has: 'bg-ok/20 text-ok',
  waiting: 'bg-warn/20 text-warn',
  deleted: 'bg-gray-800 text-gray-300',
  lapsed: 'bg-gray-800 text-gray-300',
  withdrawn: 'bg-gray-800 text-gray-300',
  same_map: 'bg-kivu/20 text-kivu',
};

const NAMED = 5; // of what went along; a farm can have a hundred phone photos

function says(s: Shared): string {
  if (s.now === 'has') return 'Has their own map';
  if (s.now === 'deleted') return 'Deleted their map';
  if (s.now === 'waiting') return `Invited, waits until ${s.until ? dayMonth(new Date(s.until)) : 'they open it'}`;
  if (s.now === 'lapsed') return 'Invited, never opened';
  if (s.now === 'withdrawn') return 'Invitation withdrawn';
  return 'Works on the same map';
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api/admin/companies/${path}`, { credentials: 'same-origin', ...init });
  const body = await res.json().catch(() => null);
  if (!res.ok) throw new Error(typeof body?.detail === 'string' ? body.detail : refusedWithoutWords(res.status));
  return body;
}

interface Person {
  id: string;
  email: string;
  company: string | null;
  asked_today: number;
  a_day: number | null; // null: no limit; 0: none at all
  owner: boolean;
  industries: string[]; // open to them; none: their company has none yet
  decides: 'ingabe' | 'company' | 'owner'; // who says so: only of somebody without a company it is the owner
}

interface Industry {
  key: string;
  label: string;
}

const QUESTIONS_KEY = ['sage-questions'];
const NO_LIMIT = 'no-limit';

function aDay(n: number | null): string {
  if (n === null) return 'No limit';
  return n === 0 ? 'Sage off' : `${n} a day`;
}

function opens(open: string[], industries: Industry[]): string {
  if (open.length === 0) return 'No industry yet';
  const names = open.map((key) => industries.find((i) => i.key === key)?.label ?? key);
  return names.length === 1 ? `${names[0]} only` : names.join(' and ');
}

const PICK =
  'h-11 rounded-md border border-gray-700 bg-gray-900 px-2 text-sm text-gray-100 focus-visible:outline-2 focus-visible:outline-caramel sm:h-9';

function WhatEachMayUse() {
  const queryClient = useQueryClient();
  const { data, error } = useQuery({
    queryKey: QUESTIONS_KEY,
    queryFn: () => call<{ people: Person[]; usual: number; industries: Industry[] }>('questions'),
    retry: false,
  });
  const decide = useMutation({
    mutationFn: ({ person, about, choice }: { person: Person; about: 'questions' | 'industries'; choice: object; said: string }) =>
      call(`${about}/${person.id}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(choice),
      }),
    onSuccess: (_, { person, said }) => toast.success(`${person.email}: ${said}`),
    onError: (err: Error) => toast.error(err.message),
    onSettled: () => queryClient.invalidateQueries({ queryKey: QUESTIONS_KEY }),
  });

  return (
    <section aria-labelledby="what-each-may-use" className="flex flex-col gap-2">
      <h2 id="what-each-may-use" className="m-0 text-base font-semibold">
        What each person may use
      </h2>
      {error && <TroubleBox>{(error as Error).message}</TroubleBox>}
      {data && (
        <>
          <p className="m-0 text-sm text-gray-400">
            Someone you share a map with sees only the industry of that map, until you open the other one here. Someone from outside your
            company starts with {data.usual} questions to Sage a day; Sage off also stops close looks at photos and reading farm documents.
            A change counts at once.
          </p>
          <ul className="m-0 list-none divide-y divide-gray-800 rounded-md border border-gray-700 p-0">
            {data.people.map((p) => {
              const choices = [...new Set([null, data.usual, 0, p.a_day])];
              return (
                <li key={p.id} className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-2 text-sm">
                  <div className="min-w-0 flex-1 basis-52">
                    <div className="break-words">{p.email}</div>
                    <div className="text-xs text-gray-400">
                      {p.company ?? 'No company'} · {p.asked_today} asked today
                    </div>
                  </div>
                  {p.decides === 'owner' ? (
                    <select
                      className={PICK}
                      aria-label={`Industries open to ${p.email}`}
                      value={p.industries.join()}
                      disabled={decide.isPending}
                      onChange={(e) => {
                        const industries = e.target.value.split(',');
                        decide.mutate({ person: p, about: 'industries', choice: { industries }, said: opens(industries, data.industries) });
                      }}
                    >
                      {[...data.industries.map((i) => [i.key]), data.industries.map((i) => i.key)].map((open) => (
                        <option key={open.join()} value={open.join()}>
                          {opens(open, data.industries)}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <span className="text-gray-400">{opens(p.industries, data.industries)}</span>
                  )}
                  {p.owner ? (
                    <span className="text-gray-400">You: no limit</span>
                  ) : (
                    <select
                      className={PICK}
                      aria-label={`Questions to Sage for ${p.email}`}
                      value={String(p.a_day ?? NO_LIMIT)}
                      disabled={decide.isPending}
                      onChange={(e) => {
                        const a_day = e.target.value === NO_LIMIT ? null : Number(e.target.value);
                        decide.mutate({ person: p, about: 'questions', choice: { a_day }, said: aDay(a_day).toLowerCase() });
                      }}
                    >
                      {choices.map((n) => (
                        <option key={String(n)} value={String(n ?? NO_LIMIT)}>
                          {aDay(n)}
                        </option>
                      ))}
                    </select>
                  )}
                </li>
              );
            })}
          </ul>
        </>
      )}
    </section>
  );
}

export default function Sharing() {
  const { me } = useWorkOSSession();
  usePageTitle('Sharing');
  const { data, error, isLoading } = useQuery({
    queryKey: ['sharing-record'],
    queryFn: async () => (await call<{ shared: Shared[] }>('sharing')).shared,
    enabled: !!me?.is_owner,
    retry: false,
  });

  if (me && !me.is_owner) {
    return (
      <div className="p-6 text-gray-300">
        <h1 className="text-xl font-semibold text-gray-100">Sharing</h1>
        <p className="mt-2">Only the owner of Ingabe can see this.</p>
      </div>
    );
  }

  const count = (is: (s: Shared) => boolean) => (data ?? []).filter(is).length;
  const facts: [number, string][] = [
    [count(() => true), 'shared'],
    [count((s) => s.now === 'has'), 'have their own map'],
    [count((s) => s.now === 'waiting'), 'invited and waiting'],
    [new Set((data ?? []).filter((s) => s.new_person).map((s) => s.to)).size, 'new to Ingabe'],
  ];

  return (
    <div className="flex w-full max-w-5xl flex-col gap-6 p-6 text-gray-100">
      <h1 className="text-xl font-semibold">Sharing</h1>
      {me && <WhatEachMayUse />}
      <h2 className="m-0 -mb-3 text-base font-semibold">Maps that were shared</h2>
      {error && <TroubleBox>{(error as Error).message}</TroubleBox>}
      {isLoading && <p className="text-sm text-gray-400">Loading…</p>}
      {data && data.length === 0 && <p className="text-sm text-gray-400">Nobody has shared a map yet.</p>}
      {data && data.length > 0 && (
        <>
          <p className="m-0 flex flex-wrap gap-x-6 gap-y-1 text-sm text-gray-400">
            {facts.map(([n, of]) => (
              <span key={of}>
                <b className="text-base font-semibold text-gray-100">{n}</b> {of}
              </span>
            ))}
          </p>
          <ul className="m-0 flex list-none flex-col gap-2 p-0" aria-label="Every map that was shared">
            {data.map((s, i) => (
              <li key={i} className="flex flex-col gap-2 rounded-md border border-gray-700 p-4 text-sm">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <span className="text-base font-medium">{s.map ?? 'A map without a name'}</span>
                  <span className={`rounded px-2 py-0.5 text-xs ${LOOK[s.now]}`}>{says(s)}</span>
                  {s.new_person && <span className="rounded bg-caramel/20 px-2 py-0.5 text-xs text-caramel">New to Ingabe</span>}
                  <span className="text-gray-400 sm:ml-auto">{s.at ? dayAndTime(new Date(s.at)) : 'Before 23 Dec 2026, day not kept'}</span>
                </div>
                <dl className="m-0 grid grid-cols-[4.5rem_1fr] gap-x-3 gap-y-1 [&_dd]:m-0 [&_dd]:break-words [&_dt]:text-gray-400">
                  <dt>From</dt>
                  <dd>
                    {s.from ?? 'Someone no longer here'}
                    {s.passed_on && <span className="text-gray-400"> · from a map they were given</span>}
                  </dd>
                  <dt>To</dt>
                  <dd>
                    {s.to}
                    {s.got_at && s.at && s.got_at.slice(0, 16) !== s.at.slice(0, 16) && (
                      <span className="text-gray-400"> · got it {dayAndTime(new Date(s.got_at))}</span>
                    )}
                  </dd>
                  <dt>Where</dt>
                  <dd>{s.place ?? <span className="text-gray-400">Not known</span>}</dd>
                  {s.gave.length > 0 && (
                    <>
                      <dt>With</dt>
                      <dd>
                        {s.gave.slice(0, NAMED).join(', ')}
                        {s.gave.length > NAMED && <span className="text-gray-400"> and {s.gave.length - NAMED} more</span>}
                      </dd>
                    </>
                  )}
                </dl>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
