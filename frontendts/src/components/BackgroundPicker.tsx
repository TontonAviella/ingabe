/** What lies under the farm: each background as a picture with its name. */
export function BackgroundPicker({
  names,
  labels,
  current,
  onChoose,
}: {
  names: string[];
  labels: Record<string, string>;
  current: string;
  onChoose: (name: string) => void;
}) {
  if (names.length < 2) return null;
  return (
    <fieldset className="m-0 border-0 px-2 py-0">
      <legend className="float-left w-full pb-2 text-[13px] text-fg-muted">Background</legend>
      <div className="clear-both grid grid-cols-4 gap-2">
        {names.map((name) => (
          <label
            key={name}
            className={`flex cursor-pointer flex-col overflow-hidden rounded-[10px] border text-center text-[12px] leading-tight focus-within:ring-2 focus-within:ring-caramel ${
              name === current ? 'border-caramel text-caramel' : 'border-line text-fg-soft hover:border-fg-subtle hover:text-fg'
            }`}
          >
            <input type="radio" name="background" className="sr-only" checked={name === current} onChange={() => onChoose(name)} />
            <img
              src={`/api/basemaps/render.png?basemap=${encodeURIComponent(name)}`}
              alt=""
              loading="lazy"
              className="h-12 w-full bg-raised object-cover"
              // its name still says what it is
              onError={(e) => {
                e.currentTarget.hidden = true;
              }}
            />
            <span className="flex min-h-9 items-center justify-center px-1">{labels[name] ?? name}</span>
          </label>
        ))}
      </div>
    </fieldset>
  );
}
