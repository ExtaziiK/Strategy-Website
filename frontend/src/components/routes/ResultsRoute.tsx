"use client";
import { useSearchParams } from "next/navigation";
import StrategyResults from "@/components/results/StrategyResults";
import { StrategyNotFound } from "@/components/states";

export default function ResultsRoute() {
  const id = useSearchParams().get("id");
  return id ? <StrategyResults key={id} id={id} /> : <StrategyNotFound />;
}
