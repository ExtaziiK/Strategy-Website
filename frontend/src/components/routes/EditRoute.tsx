"use client";
import { useSearchParams } from "next/navigation";
import EditStrategy from "@/components/builder/EditStrategy";
import { StrategyNotFound } from "@/components/states";

export default function EditRoute() {
  const id = useSearchParams().get("id");
  return id ? <EditStrategy key={id} id={id} /> : <StrategyNotFound />;
}
