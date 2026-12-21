/** Where the middle of the map is, from the district down: "Karongi › Ruganda › Kivumu › Murambi". A phone has room for
 * the last two. */
export function MapPlace({ names, className = '' }: { names: string[]; className?: string }) {
  if (names.length === 0) return null;
  return (
    <ol aria-label="This place" className={`m-0 flex min-w-0 list-none items-center gap-1.5 text-[12px] text-fg-muted ${className}`}>
      {names.map((name, i) => (
        <li key={`${i} ${name}`} className={`items-center gap-1.5 ${i < names.length - 2 ? 'hidden sm:flex' : 'flex'}`}>
          {i > 0 && (
            <span aria-hidden="true" className={`text-fg-subtle ${i === names.length - 2 ? 'max-sm:hidden' : ''}`}>
              ›
            </span>
          )}
          <span className="whitespace-nowrap">{name}</span>
        </li>
      ))}
    </ol>
  );
}
