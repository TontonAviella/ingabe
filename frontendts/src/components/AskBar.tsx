import { ArrowUp } from 'lucide-react';

/** The question box at the foot of the map: asking is one step away, whatever the drawer shows. What is typed goes to
 * Sage. While the box is in use, the questions this photo already answers are listed above it (put in `slot` by the
 * cards); taking one opens its answer in the drawer. */
export function AskBar({
  placeholder,
  value,
  onChange,
  onAsk,
  slot,
  drawerOpen,
}: {
  placeholder: string;
  value: string;
  onChange: (value: string) => void;
  onAsk: (question: string) => void;
  slot: (element: HTMLDivElement | null) => void;
  drawerOpen: boolean;
}) {
  return (
    // The list is after the box in the page and above it on the screen: the Tab key goes from the box to the list.
    <div
      className={`group pointer-events-none absolute bottom-[68px] left-1/2 z-30 flex w-[calc(100%-1rem)] max-w-[34rem] -translate-x-1/2 flex-col-reverse gap-2 lg:bottom-7 ${drawerOpen ? 'max-lg:hidden' : ''}`}
    >
      <form
        className="pointer-events-auto flex min-h-12 w-full items-center rounded-full border border-line bg-panel/95 pr-1.5 shadow-[0_12px_32px_rgba(0,0,0,0.45)] focus-within:border-caramel/60"
        onSubmit={(e) => {
          e.preventDefault();
          if (value.trim()) onAsk(value.trim());
        }}
      >
        <input
          className="h-12 min-w-0 flex-1 bg-transparent px-5 text-[15px] text-ellipsis text-fg outline-none placeholder:text-fg-muted"
          placeholder={placeholder}
          aria-label={placeholder}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Escape') e.currentTarget.blur();
          }}
        />
        <button
          type="submit"
          aria-label="Ask"
          title="Ask Sage"
          disabled={!value.trim()}
          className="relative flex size-9 shrink-0 after:absolute after:-inset-1 cursor-pointer items-center justify-center rounded-full bg-caramel text-panel hover:bg-caramel-hi disabled:cursor-default disabled:opacity-40"
        >
          <ArrowUp className="size-4" aria-hidden="true" />
        </button>
      </form>
      {/* A press on the list must not take the focus from the box first: the list would close under the finger. */}
      <div
        ref={slot}
        role="presentation"
        onMouseDown={(e) => e.preventDefault()}
        className={`pointer-events-auto hidden w-full flex-col rounded-[18px] border border-line bg-panel/95 p-1.5 shadow-[0_12px_32px_rgba(0,0,0,0.45)] empty:hidden! ${drawerOpen ? '' : 'group-focus-within:flex'}`}
      />
    </div>
  );
}
