"use client";
/** Pieces shared by the dashboard's table rows and grid cards, so both views read identically. */
import { useState } from "react";
import { errorMessage } from "@/lib/format";
import { directionOf } from "@/lib/rules";
import type { StrategyConfig } from "@/lib/types";

/** Inline delete confirmation: ask, then delete, and surface a failure without losing the row. */
export function useStrategyDelete(id: string, onDelete: (id: string) => Promise<void>) {
  const [confirming, setConfirming] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const remove = async () => {
    setDeleting(true);
    setError(null);
    try {
      // On success the parent drops the strategy and this component unmounts.
      await onDelete(id);
    } catch (err) {
      setError(errorMessage(err, "Could not delete the strategy."));
      setDeleting(false);
      setConfirming(false);
    }
  };

  return { confirming, setConfirming, deleting, error, remove };
}

export function roiTone(value: number | null | undefined): string {
  if (value == null || value === 0) return "text-fg";
  return value > 0 ? "text-up" : "text-down";
}

export function formatWinRate(value: number | null | undefined): string {
  return value != null ? `${value.toFixed(1)}%` : "—";
}

/** Drawdown is stored as a positive percentage and shown as a loss. */
export function formatDrawdown(value: number | null | undefined): string {
  if (value == null) return "—";
  return value > 0 ? `\u2212${value.toFixed(1)}%` : "0%";
}

export function directionLabel(config: StrategyConfig): string {
  const dir = directionOf(config);
  return dir === "short" ? "Short" : dir === "both" ? "Long & short" : "Long";
}
