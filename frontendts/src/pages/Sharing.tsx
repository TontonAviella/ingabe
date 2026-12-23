import { useQuery } from '@tanstack/react-query';
import { useWorkOSSession } from '@/components/auth/WorkOSSession';
import { TroubleBox } from '@/components/Trouble';
import { usePageTitle } from '@/hooks/usePageTitle';
import { dayAndTime, dayMonth } from '@/lib/dates';
import { refusedWithoutWords } from '@/lib/mapLoadError';

// The owner of Ingabe sees every map that was shared, at once: who, to whom, when, which map, where it is and what went
// along, and what came of it (Roger, 2026-12-23). It only shows the record (src/services/sharing_record.py).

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

async function read(): Promise<Shared[]> {
  const res = await fetch('/api/admin/companies/sharing', { credentials: 'same-origin' });
  const body = await res.json().catch(() => null);
  if (!res.ok) throw new Error(body?.detail ?? refusedWithoutWords(res.status));
  return body.shared;
}

export default function Sharing() {
  const { me } = useWorkOSSession();
  usePageTitle('Sharing');
  const { data, error, isLoading } = useQuery({ queryKey: ['sharing-record'], queryFn: read, enabled: !!me?.is_owner, retry: false });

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
