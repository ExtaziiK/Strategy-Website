"use client";
import { useState, type InputHTMLAttributes, type KeyboardEvent } from "react";
import { cn } from "@/lib/format";
import { CONTROL, CONTROL_MD, CONTROL_SM, fill } from "./field";

interface Props extends Omit<InputHTMLAttributes<HTMLInputElement>, "value" | "onChange" | "type" | "min" | "max" | "step" | "size" | "prefix"> {
  value: number;
  onChange: (value: number) => void;
  min?: number;
  max?: number;
  step?: number;
  integer?: boolean;
  prefix?: string;
  suffix?: string;
  size?: "sm" | "md";
}

function parse(text: string): number | null {
  const cleaned = text.trim().replace(/,/g, "");
  if (cleaned === "" || cleaned === "-" || cleaned === ".") return null;
  const n = Number(cleaned);
  return Number.isFinite(n) ? n : null;
}

const show = (n: number) => String(Number.isFinite(n) ? n : "");

/**
 * A numeric text field that keeps what you type (empty, "0.", out of range...) until it is a valid
 * number, so editing never fights you. Valid values are committed immediately; invalid text is
 * flagged and reverts to the last valid value on blur.
 */
export function NumberInput({
  value,
  onChange,
  min = -Infinity,
  max = Infinity,
  step = 1,
  integer = false,
  prefix,
  suffix,
  size = "md",
  className,
  onBlur,
  onKeyDown,
  ...props
}: Props) {
  const [text, setText] = useState(() => show(value));
  const [synced, setSynced] = useState(value);
  // Adopt values set from outside (templates, copy A -> B, ...) without clobbering typing.
  if (value !== synced) {
    setSynced(value);
    if (parse(text) !== value) setText(show(value));
  }

  const accept = (n: number | null): n is number =>
    n !== null && n >= min && n <= max && (!integer || Number.isInteger(n));
  const valid = accept(parse(text));

  const commit = (next: string) => {
    setText(next);
    const n = parse(next);
    if (accept(n) && n !== value) onChange(n);
  };

  const handleKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    onKeyDown?.(e);
    if (e.defaultPrevented || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return;
    e.preventDefault();
    const base = parse(text) ?? value;
    const delta = (e.key === "ArrowUp" ? 1 : -1) * step * (e.shiftKey ? 10 : 1);
    const next = Math.min(max, Math.max(min, Math.round((base + delta) * 1e6) / 1e6));
    commit(show(integer ? Math.round(next) : next));
  };

  const input = (
    <input
      type="text"
      inputMode={integer && min >= 0 ? "numeric" : "decimal"}
      autoComplete="off"
      spellCheck={false}
      value={text}
      aria-invalid={!valid || undefined}
      data-invalid={!valid || undefined}
      onChange={(e) => commit(e.target.value)}
      onBlur={(e) => {
        setText(show(value));
        onBlur?.(e);
      }}
      onKeyDown={handleKeyDown}
      className={cn(
        CONTROL,
        prefix || suffix ? "w-full" : fill(className),
        size === "sm" ? CONTROL_SM : CONTROL_MD,
        "tabular-nums",
        prefix ? (size === "sm" ? "pl-5" : "pl-6") : size === "sm" ? "pl-2.5" : "pl-3",
        suffix ? (suffix.length > 2 ? "pr-12" : "pr-7") : size === "sm" ? "pr-2.5" : "pr-3",
        !prefix && !suffix && className,
      )}
      {...props}
    />
  );

  if (!prefix && !suffix) return input;
  return (
    <div className={cn("relative min-w-0", fill(className), className)}>
      {prefix && (
        <span className="pointer-events-none absolute inset-y-0 left-2.5 flex items-center text-xs text-faint">{prefix}</span>
      )}
      {input}
      {suffix && (
        <span className="pointer-events-none absolute inset-y-0 right-2.5 flex items-center text-xs text-faint">{suffix}</span>
      )}
    </div>
  );
}
