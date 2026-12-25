import { Loader2 } from 'lucide-react';

/** A whole page that waits for the server. `away`: it did not answer, and is asked again until it does. */
export function NoAnswerYet({ what, away }: { what: string; away: boolean }) {
  return (
    <div role="status" className="flex min-h-screen w-full flex-col items-center justify-center gap-4 bg-canvas p-6 text-center">
      <Loader2 className="h-5 w-5 animate-spin text-fg-subtle" aria-hidden="true" />
      {away ? (
        <p className="m-0 max-w-sm text-[14px] leading-snug text-fg-soft">
          Ingabe is not answering right now. This page opens by itself when it does.
        </p>
      ) : (
        <span className="sr-only">{what}</span>
      )}
    </div>
  );
}
