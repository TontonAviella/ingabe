// The buttons of the Fields drawer, wherever they stand in it: 44 px tall under a finger, 36 px with a mouse.
const button =
  'min-h-11 px-3 rounded-[12px] text-[13px] font-semibold cursor-pointer disabled:cursor-default disabled:opacity-50 pointer-fine:min-h-9';
export const PLAIN = `${button} bg-raised text-fg hover:bg-line`;
/** The one thing to do next. */
export const STRONG = `${button} bg-caramel text-panel hover:bg-caramel-hi`;
export const TEXT_BUTTON =
  'inline-flex min-h-11 min-w-11 cursor-pointer items-center px-2 text-[12.5px] text-fg-soft underline disabled:opacity-50 pointer-fine:min-h-9';
