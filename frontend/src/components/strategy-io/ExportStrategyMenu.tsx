"use client";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { buttonClass } from "@/components/ui/button";
import { Icon } from "@/components/ui/icons";
import { cn } from "@/lib/format";
import { serializeStrategy, strategyFilename } from "@/lib/strategy-io";
import type { StrategyConfig } from "@/lib/types";

/** Saves `{ schema, name, config }` as `<slug>.strategy.json`. */
export function downloadStrategyJson(name: string, config: StrategyConfig): string {
  const filename = strategyFilename(name);
  const blob = new Blob([serializeStrategy(name, config)], { type: "application/json;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return filename;
}

/**
 * The async Clipboard API only exists in secure contexts, and a self-hosted backtester is often
 * served over plain HTTP on a LAN or VPS address, so fall back to copying a hidden selection.
 */
async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Permission denied or document not focused: try the fallback.
  }
  try {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    area.style.pointerEvents = "none";
    document.body.appendChild(area);
    area.select();
    const copied = document.execCommand("copy");
    area.remove();
    return copied;
  } catch {
    return false;
  }
}

type Feedback = { tone: "ok" | "error"; text: string };

/**
 * "Export JSON" with two actions: copy to the clipboard, or download a `.json` file. The strategy
 * is read through `getStrategy` at click time, so a builder draft is only serialised when asked.
 */
export function ExportStrategyMenu({
  getStrategy,
  size = "sm",
  variant = "secondary",
  className,
}: {
  getStrategy: () => { name: string; config: StrategyConfig };
  size?: "xs" | "sm";
  variant?: "secondary" | "ghost";
  className?: string;
}) {
  const [open, setOpen] = useState(false);
  const [feedback, setFeedback] = useState<Feedback | null>(null);
  const wrapper = useRef<HTMLDivElement | null>(null);
  const trigger = useRef<HTMLButtonElement | null>(null);
  const menu = useRef<HTMLDivElement | null>(null);
  const menuId = useId();

  const close = useCallback((refocus: boolean) => {
    setOpen(false);
    if (refocus) trigger.current?.focus();
  }, []);

  useEffect(() => {
    if (!open) return;
    menu.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
    const onPointerDown = (event: MouseEvent) => {
      if (!wrapper.current?.contains(event.target as Node)) setOpen(false);
    };
    window.addEventListener("mousedown", onPointerDown);
    return () => window.removeEventListener("mousedown", onPointerDown);
  }, [open]);

  useEffect(() => {
    if (!feedback) return;
    const timer = setTimeout(() => setFeedback(null), feedback.tone === "ok" ? 2200 : 4000);
    return () => clearTimeout(timer);
  }, [feedback]);

  const onMenuKey = (event: React.KeyboardEvent) => {
    const items = Array.from(menu.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? []);
    const index = items.indexOf(document.activeElement as HTMLElement);
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      close(true);
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const step = event.key === "ArrowDown" ? 1 : -1;
      items[(index + step + items.length) % items.length]?.focus();
    } else if (event.key === "Home" || event.key === "End") {
      event.preventDefault();
      items[event.key === "Home" ? 0 : items.length - 1]?.focus();
    } else if (event.key === "Tab") {
      setOpen(false);
    }
  };

  const copy = async () => {
    const { name, config } = getStrategy();
    close(true);
    const copied = await copyText(serializeStrategy(name, config));
    // The selection fallback moves focus; hand it back to the trigger.
    trigger.current?.focus();
    setFeedback(copied ? { tone: "ok", text: "Copied JSON" } : { tone: "error", text: "Couldn't copy: use Download" });
  };

  const download = () => {
    const { name, config } = getStrategy();
    close(true);
    const filename = downloadStrategyJson(name, config);
    setFeedback({ tone: "ok", text: `Downloaded ${filename}` });
  };

  const itemClass =
    "flex w-full cursor-pointer items-center gap-2 px-3 py-2 text-left text-[13px] text-muted transition-colors hover:bg-raised hover:text-fg focus-visible:bg-raised focus-visible:text-fg focus-visible:outline-none";
  const confirmed = feedback?.tone === "ok" && feedback.text === "Copied JSON";

  return (
    <div ref={wrapper} className={cn("relative shrink-0", className)}>
      <button
        ref={trigger}
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        onClick={() => setOpen((value) => !value)}
        onKeyDown={(event) => {
          if ((event.key === "ArrowDown" || event.key === "ArrowUp") && !open) {
            event.preventDefault();
            setOpen(true);
          }
        }}
        title="Export this strategy as JSON"
        className={buttonClass(variant, size, false, "aria-expanded:border-line-strong aria-expanded:bg-hover aria-expanded:text-fg")}
      >
        <Icon name={confirmed ? "check" : "download"} size={14} className={cn(confirmed && "text-up")} />
        {confirmed ? "Copied JSON" : "Export JSON"}
        <Icon name="chevronDown" size={12} className={cn("text-faint transition-transform motion-reduce:transition-none", open && "rotate-180")} />
      </button>

      {open && (
        <div
          ref={menu}
          id={menuId}
          role="menu"
          aria-label="Export strategy"
          onKeyDown={onMenuKey}
          className="absolute left-0 top-[calc(100%+6px)] z-50 w-56 overflow-hidden rounded-lg border border-line-strong bg-panel py-1 shadow-xl shadow-black/40"
        >
          <button type="button" role="menuitem" tabIndex={-1} onClick={() => void copy()} className={itemClass}>
            <Icon name="copy" size={14} className="shrink-0" />
            <span className="flex-1">Copy JSON</span>
            <span className="text-[11px] text-faint">Clipboard</span>
          </button>
          <button type="button" role="menuitem" tabIndex={-1} onClick={download} className={itemClass}>
            <Icon name="download" size={14} className="shrink-0" />
            <span className="flex-1">Download .json</span>
            <span className="text-[11px] text-faint">File</span>
          </button>
          <p className="border-t border-line px-3 pb-1.5 pt-2 text-[11px] leading-4 text-faint">
            Import it later from Strategies › Import JSON.
          </p>
        </div>
      )}

      {/* Announced without moving focus; the visible confirmation lives on the trigger itself. */}
      <span role="status" aria-live="polite" className="sr-only">
        {feedback?.text ?? ""}
      </span>
      {feedback?.tone === "error" && (
        <p className="absolute left-0 top-[calc(100%+6px)] z-40 whitespace-nowrap rounded-md border border-down/30 bg-panel px-2 py-1 text-xs text-down shadow-lg shadow-black/30">
          {feedback.text}
        </p>
      )}
    </div>
  );
}
