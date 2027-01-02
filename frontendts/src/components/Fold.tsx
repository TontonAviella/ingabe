import { ChevronRight } from 'lucide-react';
import type { ReactNode } from 'react';

/** Something more to read, folded away behind its name; the arrow says it opens. */
export function Fold({ label, children }: { label: string; children: ReactNode }) {
  return (
    <details className="group text-[13px] leading-snug text-fg-soft">
      <summary className="flex min-h-11 cursor-pointer list-none items-center gap-1 font-semibold text-caramel hover:text-caramel-hi pointer-fine:min-h-9 [&::-webkit-details-marker]:hidden">
        {label}
        <ChevronRight className="size-4 transition-transform group-open:rotate-90" aria-hidden="true" />
      </summary>
      <div className="flex flex-col gap-1.5 [&>p]:m-0">{children}</div>
    </details>
  );
}
