"use client";
import { useSearchParams } from "next/navigation";
import EditStrategy from "@/components/builder/EditStrategy";
import { parseWorkspace } from "@/components/builder/StrategyBuilder";
import { StrategyNotFound } from "@/components/states";

export default function EditRoute() {
  const params = useSearchParams();
  const id = params.get("id");
  const workspace = parseWorkspace(params.get("workspace"));
  return id ? <EditStrategy key={`${id}:${workspace}`} id={id} initialWorkspace={workspace} /> : <StrategyNotFound />;
}
