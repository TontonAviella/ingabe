import type { ReactNode } from 'react';

/** What went wrong, said where it went wrong. This red means only that: what can be pressed is caramel. */
export function Trouble({ children, className = 'text-[13px]' }: { children: ReactNode; className?: string }) {
  return (
    <p role="alert" className={`m-0 leading-snug text-bad ${className}`}>
      {children}
    </p>
  );
}

/** The same in a box of its own, over the map or between messages; with `onDismiss` it can be put away. */
export function TroubleBox({ children, onDismiss }: { children: ReactNode; onDismiss?: () => void }) {
  return (
    <div
      role="alert"
      className="flex items-start justify-between gap-3 rounded-[12px] border border-bad/50 bg-panel bg-linear-to-r from-bad/10 to-bad/10 px-3 py-2 text-[14px] leading-snug text-fg"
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
