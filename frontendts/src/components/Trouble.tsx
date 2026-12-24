import type { ReactNode } from 'react';

/** What went wrong, said where it went wrong: beside a field, under a button. This red means only that: what can be pressed is
 * caramel. */
export function Trouble({ children, className = 'text-[13px]' }: { children: ReactNode; className?: string }) {
  return (
    <p role="alert" className={`m-0 leading-snug text-bad ${className}`}>
      {children}
    </p>
  );
}

/** The same in a box of its own, over the map or between Sage's messages; with `onDismiss` it can be put away. The box sets it
 * apart, so it needs no red (Roger, 2026-12-24, on Sage's side: "we don't also like that red color"). */
export function TroubleBox({ children, onDismiss }: { children: ReactNode; onDismiss?: () => void }) {
  return (
    <div
      role="alert"
      className="flex items-start justify-between gap-3 rounded-[12px] border border-white/20 bg-raised px-3 py-2 text-[14px] leading-snug text-fg"
    >
      <span>{children}</span>
      {onDismiss && (
        <button
          type="button"
          onClick={onDismiss}
          className="shrink-0 cursor-pointer text-[13px] font-semibold text-caramel hover:text-caramel-hi"
        >
          Dismiss
        </button>
      )}
    </div>
  );
}
