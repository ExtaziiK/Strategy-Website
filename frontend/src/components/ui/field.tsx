import type { InputHTMLAttributes, ReactNode, SelectHTMLAttributes } from "react";
import { cn } from "@/lib/format";

// Focus draws a 2px cobalt outline over the 1px border (offset -1px), so the control never shifts.
export const CONTROL =
  "min-w-0 border border-line bg-raised text-fg transition-colors placeholder:text-faint hover:border-line-strong focus-visible:border-brand focus-visible:outline-2 focus-visible:-outline-offset-1 focus-visible:outline-brand disabled:cursor-not-allowed disabled:opacity-50 aria-[invalid=true]:border-down aria-[invalid=true]:focus-visible:outline-down";

/** Size classes, kept apart from CONTROL so no property is set twice. */
export const CONTROL_MD = "h-9 rounded-md text-sm";
export const CONTROL_SM = "h-8 rounded-md text-[13px]";
const PAD = { md: "px-3", sm: "px-2.5" } as const;

/** Controls fill their container unless the caller sets a width (`w-full` would beat `w-14`). */
export const fill = (className?: string) => (/(^|\s)w-/.test(className ?? "") ? undefined : "w-full");

export function Field({
  label,
  hint,
  error,
  children,
  className,
}: {
  label: ReactNode;
  hint?: ReactNode;
  error?: string | null;
  children: ReactNode;
  className?: string;
}) {
  return (
    <label className={cn("block min-w-0", className)}>
      <span className="mb-1.5 block text-xs font-medium text-muted">{label}</span>
      {children}
      {error ? (
        <span className="mt-1 block text-xs text-down">{error}</span>
      ) : (
        hint && <span className="mt-1 block text-xs text-faint">{hint}</span>
      )}
    </label>
  );
}

export function TextInput({ className, ...props }: InputHTMLAttributes<HTMLInputElement>) {
  return <input className={cn(CONTROL, CONTROL_MD, PAD.md, fill(className), className)} {...props} />;
}

export function Select({
  className,
  size = "md",
  children,
  ...props
}: Omit<SelectHTMLAttributes<HTMLSelectElement>, "size"> & { size?: "sm" | "md" }) {
  return (
    <select className={cn(CONTROL, size === "sm" ? CONTROL_SM : CONTROL_MD, size === "sm" ? "pl-2.5" : "pl-3", fill(className), "select-chevron cursor-pointer appearance-none truncate", className)} {...props}>
      {children}
    </select>
  );
}
