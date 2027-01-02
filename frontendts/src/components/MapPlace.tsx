/** Where the middle of the map is, from the district down: "Karongi › Ruganda › Kivumu › Murambi". A phone has room for
 * the last two. Where there is still too little, the far end is cut, never the place itself. */
export function MapPlace({ names, className = '' }: { names: string[]; className?: string }) {
  if (names.length === 0) return null;
  return (
    <ol
      aria-label="This place"
      className={`m-0 flex w-fit max-w-full list-none items-center justify-end gap-1.5 overflow-hidden text-[12px] text-fg-muted ${className}`}
    >
      {names.map((name, i) => (
        <li
          key={`${i} ${name}`}
          className={`items-center gap-1.5 ${i < names.length - 2 ? 'hidden sm:flex sideways:max-md:hidden' : 'flex'}`}
        >
          {i > 0 && (
            <span aria-hidden="true" className={`text-fg-subtle ${i === names.length - 2 ? 'max-sm:hidden sideways:max-md:hidden' : ''}`}>
              ›
            </span>
          )}
          <span className="whitespace-nowrap">{name}</span>
        </li>
      ))}
    </ol>
  );
}
