import { LoaderCircle } from 'lucide-react';
import { useState } from 'react';

export interface CropOption {
  id: string;
  label: string;
  /** "Fallow or bare" and the like: never mixed with a crop. */
  alone?: boolean;
}

// The crops offered first; the rest open behind "Other crops".
const COMMON = ['maize', 'cassava', 'beans', 'banana', 'irish_potato', 'sweet_potato', 'fallow_or_bare'];

/** Say what grows in a plot: one crop, or several when they grow mixed, the main crop first. The question cards and
 * the Fields panel use this same picker. */
export function CropPicker({
  where,
  options,
  most,
  named = [],
  saving,
  disabled,
  onSave,
  onCancel,
}: {
  /** The plot or field, for screen readers ("Field 7"). */
  where: string;
  options: CropOption[];
  /** How many crops one plot can hold. */
  most: number;
  named?: string[];
  saving: boolean;
  disabled?: boolean;
  onSave: (crops: string[]) => void;
  onCancel?: () => void;
}) {
  const [crops, setCrops] = useState<string[]>(named);
  const [more, setMore] = useState(named.some((c) => !COMMON.includes(c)));
  const alone = (id: string) => options.find((o) => o.id === id)?.alone ?? false;
  const tap = (id: string) =>
    setCrops((now) => {
      if (now.includes(id)) return now.filter((c) => c !== id);
      if (alone(id) || now.some(alone)) return [id];
      return now.length < most ? [...now, id] : now;
    });
  const common = options.filter((o) => COMMON.includes(o.id));
  const rest = options.filter((o) => !COMMON.includes(o.id));
  const full = crops.length >= most;
  // nothing to save: no crop chosen, unless that takes off what was named before
  const same = crops.join() === named.join();
  return (
    <fieldset className="m-0 flex min-w-0 flex-col gap-2 border-0 p-0">
      <legend className="sr-only">What grows in {where}</legend>
      <div className="flex flex-wrap gap-1.5">
        {(more ? [...common, ...rest] : common).map((option) => {
          const at = crops.indexOf(option.id);
          const on = at >= 0;
          return (
            <button
              key={option.id}
              type="button"
              aria-pressed={on}
              disabled={saving || disabled || (full && !on && !option.alone)}
              onClick={() => tap(option.id)}
              className={`min-h-11 cursor-pointer rounded-full border px-3 text-[13px] font-semibold disabled:cursor-default disabled:opacity-60 pointer-fine:min-h-9 ${
                on ? 'border-caramel bg-caramel text-panel' : 'border-white/10 bg-white/[0.06] text-fg hover:bg-white/10'
              }`}
            >
              {option.label}
              {at === 0 && crops.length > 1 ? ' · main' : ''}
            </button>
          );
        })}
        {!more && rest.length > 0 && (
          <button
            type="button"
            onClick={() => setMore(true)}
            className="min-h-11 cursor-pointer rounded-full px-3 text-[13px] font-semibold text-caramel hover:bg-white/5 pointer-fine:min-h-9"
          >
            Other crops
          </button>
        )}
      </div>
      {(!same || onCancel) && (
        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={saving || disabled || same}
            onClick={() => onSave(crops)}
            className="min-h-11 cursor-pointer rounded-[12px] bg-caramel px-4 text-[13px] font-semibold text-panel disabled:cursor-default disabled:opacity-60 pointer-fine:min-h-9"
          >
            Save
          </button>
          {onCancel && (
            <button
              type="button"
              onClick={onCancel}
              className="min-h-11 cursor-pointer rounded-[12px] px-3 text-[13px] text-fg-soft hover:bg-white/5 pointer-fine:min-h-9"
            >
              Cancel
            </button>
          )}
          {saving && <LoaderCircle className="size-4 animate-spin text-caramel" aria-label="Saving" />}
        </div>
      )}
    </fieldset>
  );
}
