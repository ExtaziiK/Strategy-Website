import type { Metadata } from "next";
import EditStrategy from "@/components/builder/EditStrategy";

export const metadata: Metadata = { title: "Edit strategy" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <EditStrategy key={id} id={id} />;
}
