"use client";
import { useEffect, useRef, type RefObject } from "react";

const FOCUSABLE = [
  "a[href]",
  "button:not([disabled])",
  'input:not([disabled]):not([type="hidden"])',
  "select:not([disabled])",
  "textarea:not([disabled])",
  "iframe",
  '[contenteditable="true"]',
  '[tabindex]:not([tabindex="-1"])',
].join(",");

/** Focusable descendants that are actually rendered (a `display: none` control has no client rects). */
function focusables(root: HTMLElement): HTMLElement[] {
  return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE)).filter((el) => el.getClientRects().length > 0);
}

/**
 * Keyboard behaviour for a modal dialog, from mount to unmount:
 * - focus moves into the dialog (`initialFocus`, else the container itself, which needs `tabIndex={-1}`);
 * - Tab and Shift+Tab cycle inside it instead of escaping to the page behind;
 * - Escape calls `onClose` (captured first, so page-level Escape handlers don't also fire);
 * - the page behind stops scrolling;
 * - on unmount, focus goes back to whatever had it before the dialog opened, if that is still on the page.
 *
 * Mount the component that calls this only while the dialog is open.
 */
export function useDialogFocus(
  container: RefObject<HTMLElement | null>,
  onClose: () => void,
  initialFocus?: RefObject<HTMLElement | null>,
): void {
  // Read through a ref so a new `onClose` identity never re-runs the effect (which would steal focus back).
  const close = useRef(onClose);
  useEffect(() => {
    close.current = onClose;
  }, [onClose]);

  useEffect(() => {
    const root = container.current;
    if (!root) return;
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    (initialFocus?.current ?? root).focus({ preventScroll: true });

    const onKey = (event: KeyboardEvent) => {
      // Escape during IME composition cancels the candidate text, not the dialog.
      if (event.isComposing) return;
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        close.current();
        return;
      }
      if (event.key !== "Tab") return;
      const items = focusables(root);
      if (items.length === 0) {
        event.preventDefault();
        root.focus();
        return;
      }
      const first = items[0];
      const last = items[items.length - 1];
      const active = document.activeElement;
      const outside = !active || !root.contains(active);
      if (event.shiftKey && (outside || active === first || active === root)) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && (outside || active === last)) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("keydown", onKey, true);
      document.body.style.overflow = previousOverflow;
      if (opener?.isConnected) opener.focus({ preventScroll: true });
    };
  }, [container, initialFocus]);
}
