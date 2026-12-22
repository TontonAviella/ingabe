import { LoaderCircle } from 'lucide-react';
import { Trouble } from '@/components/Trouble';
import type { useStartInspectionCloseLook } from '@/hooks/useCloseLook';
import { useMayEdit } from '@/lib/mayEdit';

/** The one way a close look starts: a person asks for it, told first that parts of the photo go to an AI model
 * outside Ingabe. Until 2026-12-16 it started by itself when a map or a photo was opened. */
export function AskCloseLook({
  working,
  start,
  of,
  sends = `pictures from ${of}`,
}: {
  working: boolean;
  start: ReturnType<typeof useStartInspectionCloseLook>;
  of: string;
  /** What goes to the model, in words, when it is more than close-ups cut from the photo. */
  sends?: string;
}) {
  const mayEdit = useMayEdit();
  if (working || start.isPending)
    return (
      <p role="status" className="m-0 flex items-center gap-2 text-[13px] text-fg-muted">
        <LoaderCircle className="size-4 animate-spin text-caramel" aria-hidden="true" /> A close look at {of} is on its way…
      </p>
    );
  if (!mayEdit) return null;
  return (
    <div className="flex shrink-0 flex-col items-start gap-1.5">
      <button
        type="button"
        onClick={() => start.mutate()}
        className="cursor-pointer rounded-[10px] border border-caramel/40 px-3 py-2 text-[14px] font-semibold text-caramel hover:bg-caramel/10"
      >
        Take a close look
      </button>
      <p className="m-0 text-[12px] leading-snug text-fg-muted">
        Sends {sends} to the AI model behind Sage, outside Ingabe. Sage then says what a person should check.
      </p>
      {start.error && <Trouble>{start.error.message}</Trouble>}
    </div>
  );
}
