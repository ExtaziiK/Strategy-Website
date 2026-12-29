"use client";
import dynamic from "next/dynamic";
import { Skeleton } from "@/components/ui/misc";

// The charting library is only needed once results exist: keep it out of the initial bundle.

export const BacktestChart = dynamic(() => import("./BacktestChart"), {
  ssr: false,
  loading: () => <Skeleton className="h-[372px] rounded-lg sm:h-[492px]" />,
});

export const EquityChart = dynamic(() => import("./EquityChart"), {
  ssr: false,
  loading: () => <Skeleton className="mx-4 mb-4 mt-10 h-[260px] sm:h-[320px]" />,
});

export const ReturnsChart = dynamic(() => import("./EquityChart").then((m) => m.ReturnsChart), {
  ssr: false,
  loading: () => <Skeleton className="mx-4 mb-4 mt-10 h-[260px] sm:h-[320px]" />,
});

export const UnderwaterChart = dynamic(() => import("./EquityChart").then((m) => m.UnderwaterChart), {
  ssr: false,
  loading: () => <Skeleton className="mx-4 mb-4 mt-10 h-[260px] sm:h-[320px]" />,
});

export const BotLiveChart = dynamic(() => import("@/components/bots/BotLiveChart"), {
  ssr: false,
  loading: () => <Skeleton className="mt-3 h-[330px] rounded-lg" />,
});

/** Start downloading the chart code while a backtest is still running. */
export function preloadCharts(): void {
  void import("./BacktestChart");
  void import("./EquityChart");
}

export type { FocusRequest } from "./BacktestChart";
