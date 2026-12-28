"use client";
import type { ReactNode } from "react";
import { cn } from "@/lib/format";

interface Option<T extends string> {
  value: T;
  label: ReactNode;
}

export function Segmented<T extends string>({
  value,
  onChange,
  options,
  label,
  className,
}: {
  value: T;
  onChange: (value: T) => void;
  options: Option<T>[];
  label: string;
  className?: string;
}) {
  return (
    // 26px option + 2×2px padding + 2×1px border = 32px, the same height as `sm` buttons and selects.
    <div role="radiogroup" aria-label={label} className={cn("inline-flex rounded-md border border-line bg-canvas p-0.5", className)}>
      {options.map((option) => {
        const active = option.value === value;
        return (
          <button
            key={option.value}
            type="button"
            role="radio"
            aria-checked={active}
            onClick={() => onChange(option.value)}
            className={cn(
              "inline-flex h-6.5 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-brand",
              active ? "bg-hover text-fg" : "text-muted hover:text-fg",
            )}
          >
            {option.label}
          </button>
        );
      })}
    </div>
  );
}

export function Switch({
  checked,
  onChange,
  label,
}: {
  checked: boolean;
  onChange: (checked: boolean) => void;
  label: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      onClick={() => onChange(!checked)}
      className={cn(
        "relative inline-flex h-5 w-9 shrink-0 cursor-pointer rounded-full transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand",
        checked ? "bg-brand" : "bg-line-strong",
      )}
    >
      <span
        className={cn(
          "absolute left-0.5 top-0.5 h-4 w-4 rounded-full transition-transform",
          checked ? "translate-x-4 bg-brand-ink" : "bg-fg",
        )}
      />
    </button>
  );
}

/** Pressed/unpressed chip used for chart layer toggles. */
export function ToggleChip({
  pressed,
  onClick,
  swatch,
  title,
  children,
}: {
  pressed: boolean;
  onClick: () => void;
  swatch?: ReactNode;
  title?: string;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      aria-pressed={pressed}
      title={title}
      onClick={onClick}
      className={cn(
        "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-md border px-2 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-brand",
        pressed ? "border-line-strong bg-hover text-fg" : "border-line bg-transparent text-faint hover:border-line-strong hover:text-muted",
      )}
    >
      {swatch && <span className={cn("inline-flex", !pressed && "opacity-40")}>{swatch}</span>}
      {children}
    </button>
  );
}
