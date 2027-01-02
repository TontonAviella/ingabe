import { Eye, EyeOff, Loader2, MoreHorizontal } from 'lucide-react';
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { Input } from '@/components/ui/input';
import { Slider } from '@/components/ui/slider';

interface DropdownAction {
  label: string;
  action: (layerId: string) => void;
}

interface LayerListItemProps {
  name: string;
  nameClassName?: string;
  /** Sage is working on this layer now. */
  isActive?: boolean;
  /** Said after the name: how many shapes, or that the layer could not be drawn. */
  normalText?: string;
  legendSymbol?: React.ReactNode;
  layerId: string;
  dropdownActions?: { [key: string]: DropdownAction };
  isVisible?: boolean;
  onToggleVisibility?: (layerId: string) => void;
  onRename?: (layerId: string, newName: string) => void;
  title?: string;
  isLoading?: boolean;
  /** How strongly the layer is drawn, 0 to 1. */
  opacity?: number;
  onOpacityChange?: (layerId: string, opacity: number) => void;
  /** The colour a person chose for the layer (hex). */
  currentColor?: string;
  onColorChange?: (layerId: string, color: string) => void;
  /** A line about the layer, under its name. */
  children?: React.ReactNode;
}

const ICON_BUTTON =
  'flex size-11 shrink-0 cursor-pointer items-center justify-center rounded-[10px] text-fg-muted hover:bg-white/10 hover:text-fg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-caramel data-[state=open]:bg-white/10 pointer-fine:size-9';

/** One layer of the map: its name, whether it shows, and a menu with the rest. All of it stands on the row, never only
 * under a pointer: a phone has none. */
export const LayerListItem: React.FC<LayerListItemProps> = ({
  name,
  nameClassName = '',
  isActive = false,
  normalText,
  legendSymbol,
  layerId,
  dropdownActions = {},
  isVisible = true,
  onToggleVisibility,
  onRename,
  title,
  isLoading = false,
  opacity,
  onOpacityChange,
  currentColor,
  onColorChange,
  children,
}) => {
  const colorInputRef = useRef<HTMLInputElement>(null);
  const [nameValue, setNameValue] = useState(name);
  const [isDebouncing, setIsDebouncing] = useState(false);
  const [strengthOpen, setStrengthOpen] = useState(false);
  const debounceTimeoutRef = useRef<NodeJS.Timeout | null>(null);
  const unsaved = useRef<(() => void) | null>(null); // a name typed less than a second ago

  const debouncedSave = useCallback(
    (value: string) => {
      const trimmedValue = value.trim();

      if (trimmedValue && trimmedValue !== name && onRename) {
        onRename(layerId, trimmedValue);
      }
      unsaved.current = null;
      setIsDebouncing(false);
    },
    [name, onRename, layerId],
  );

  const handleNameChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const newValue = e.target.value;
    setNameValue(newValue);

    if (debounceTimeoutRef.current) {
      clearTimeout(debounceTimeoutRef.current);
    }

    setIsDebouncing(true);

    unsaved.current = () => debouncedSave(newValue);
    debounceTimeoutRef.current = setTimeout(unsaved.current, 1000);
  };

  // Update local name when prop changes
  useEffect(() => {
    setNameValue(name);
  }, [name]);

  // The list closed within that second: the name is saved all the same
  useEffect(() => {
    return () => {
      if (debounceTimeoutRef.current) {
        clearTimeout(debounceTimeoutRef.current);
      }
      unsaved.current?.();
    };
  }, []);

  const strength = opacity ?? 1;
  const hasOptions = !!onOpacityChange || !!onColorChange || Object.keys(dropdownActions).length > 0;
  return (
    <div className={`flex w-full flex-col px-2 ${isActive ? 'animate-pulse' : ''}`} title={title}>
      <div className="flex min-h-11 items-center gap-2.5">
        <span className={`flex size-5 shrink-0 items-center justify-center ${isVisible ? '' : 'opacity-40'}`}>
          {isLoading ? <Loader2 className="size-3.5 animate-spin text-fg-muted" aria-label="Loading" /> : legendSymbol}
        </span>
        {onRename ? (
          <Input
            value={nameValue}
            onChange={handleNameChange}
            aria-label="Layer name"
            className={`h-11 min-w-0 flex-1 pointer-fine:h-9 truncate rounded-[6px] border-0 !bg-transparent p-0 !text-[14px] font-medium shadow-none outline-none focus-visible:ring-2 focus-visible:ring-caramel focus-visible:ring-offset-0 ${nameClassName}`}
            title={name}
          />
        ) : (
          <span className={`min-w-0 flex-1 truncate text-[14px] font-medium ${nameClassName}`} title={name}>
            {name}
          </span>
        )}
        {isDebouncing && <Loader2 className="size-3 shrink-0 animate-spin text-fg-muted" aria-label="Saving the name" />}
        {normalText && <span className="shrink-0 text-[13px] text-fg-muted tabular-nums">{normalText}</span>}
        <div className="flex shrink-0 items-center">
          <button
            type="button"
            className={ICON_BUTTON}
            onClick={() => onToggleVisibility?.(layerId)}
            aria-label={isVisible ? `Hide layer ${name}` : `Show layer ${name}`}
            title={isVisible ? 'Hide' : 'Show'}
          >
            {isVisible ? <Eye className="size-4" aria-hidden="true" /> : <EyeOff className="size-4" aria-hidden="true" />}
          </button>
          {hasOptions ? (
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <button type="button" aria-label={`Options for ${name}`} title="Options" className={ICON_BUTTON}>
                  <MoreHorizontal className="size-4" aria-hidden="true" />
                </button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                {onOpacityChange && (
                  <DropdownMenuItem className="min-h-11 cursor-pointer pointer-fine:min-h-9" onClick={() => setStrengthOpen(true)}>
                    Strength
                  </DropdownMenuItem>
                )}
                {onColorChange && (
                  <DropdownMenuItem className="min-h-11 cursor-pointer pointer-fine:min-h-9" onClick={() => colorInputRef.current?.click()}>
                    Colour
                    {currentColor && (
                      <span className="ml-auto size-4 shrink-0 rounded-sm border border-line" style={{ backgroundColor: currentColor }} />
                    )}
                  </DropdownMenuItem>
                )}
                {Object.entries(dropdownActions).map(([key, actionConfig]) => (
                  <DropdownMenuItem
                    key={key}
                    onClick={() => actionConfig.action(layerId)}
                    className="min-h-11 cursor-pointer pointer-fine:min-h-9"
                  >
                    {actionConfig.label}
                  </DropdownMenuItem>
                ))}
              </DropdownMenuContent>
            </DropdownMenu>
          ) : (
            <span className="size-11 pointer-fine:size-9" />
          )}
        </div>
      </div>
      {children}
      {/* The browser's own colour picker, opened from the menu */}
      {onColorChange && (
        <input
          ref={colorInputRef}
          type="color"
          value={currentColor ?? '#888888'}
          className="sr-only"
          aria-label={`Colour of ${name}`}
          tabIndex={-1}
          onChange={(e) => onColorChange(layerId, e.target.value)}
        />
      )}
      {strengthOpen && onOpacityChange && (
        <div className="flex min-h-10 items-center gap-3 pb-1 pl-[30px] text-[13px] text-fg-muted">
          Strength
          <Slider
            aria-label={`Strength of ${name}`}
            min={0}
            max={1}
            step={0.05}
            value={[strength]}
            onValueChange={([val]) => onOpacityChange(layerId, val)}
            className="min-w-0 flex-1"
          />
          <span className="w-9 text-right tabular-nums">{Math.round(strength * 100)}%</span>
          <button
            type="button"
            className="min-h-11 cursor-pointer rounded-full px-2 pointer-fine:min-h-9 font-semibold text-caramel hover:text-caramel-hi"
            onClick={() => setStrengthOpen(false)}
          >
            Done
          </button>
        </div>
      )}
    </div>
  );
};
