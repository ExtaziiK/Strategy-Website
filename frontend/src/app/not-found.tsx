import { LegacyRedirect } from "@/components/routes/LegacyRedirect";
import { ButtonLink } from "@/components/ui/button";

export const metadata = { title: "Not found" };

export default function NotFound() {
  return (
    <div className="mx-auto flex max-w-md flex-col items-center py-24 text-center">
      <LegacyRedirect />
      <p className="text-sm font-medium text-brand-soft">404</p>
      <h1 className="mt-2 text-2xl font-semibold tracking-tight">This page doesn&apos;t exist</h1>
      <p className="mt-2 text-sm text-muted">The link may be broken, or the strategy was deleted.</p>
      <ButtonLink href="/" variant="primary" icon="arrowLeft" className="mt-6">
        Back to strategies
      </ButtonLink>
    </div>
  );
}
