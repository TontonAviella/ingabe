import { Link } from 'react-router-dom';
import { IngabeIcon } from '@/components/Brand';

// The rail every page has: what can be opened from here, each with its name under its picture. A column at the left
// of a wide screen; on phones and upright tablets the same as a bar along the bottom, under the thumb.
//
// Until 2026-12-22 Home had another rail than a map: pictures without names, one of them only to unfold the others, one
// repeating the industry tabs beside it, and on a phone no rail at all (Roger: labels and icons did not say enough).

/** From this width (Tailwind's `lg`) the rail is a column; narrower, a bar along the bottom. */
export const WIDE_PX = 1024;

export const RAIL =
  'flex shrink-0 items-center gap-1 border-line bg-panel p-1.5 max-lg:justify-around max-lg:border-t lg:flex-col lg:border-r';

/** One thing of the rail; `open` while what it opens is on screen. */
export const railItem = (open: boolean) =>
  `flex h-13 w-15 cursor-pointer flex-col items-center justify-center gap-1 rounded-[12px] text-[11px] leading-none font-semibold no-underline ${
    open ? 'bg-caramel/20 text-caramel' : 'text-fg-soft hover:bg-white/[0.06] hover:text-fg'
  }`;

export function HomeLink({ here = false }: { here?: boolean }) {
  return (
    <Link to="/" className={`${railItem(here)} lg:mb-2`} aria-current={here ? 'page' : undefined} title="All your maps">
      <IngabeIcon className="size-6" />
      Home
    </Link>
  );
}
