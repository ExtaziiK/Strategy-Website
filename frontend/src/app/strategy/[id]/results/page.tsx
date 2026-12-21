import type { Metadata } from "next";
import StrategyResults from "@/components/results/StrategyResults";

export const metadata: Metadata = { title: "Results" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <StrategyResults key={id} id={id} />;
}
