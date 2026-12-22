import Link from "next/link";
import type { ButtonHTMLAttributes, ComponentProps, ReactNode } from "react";
import { cn } from "@/lib/format";
import { Icon, type IconName } from "./icons";
import { Spinner } from "./misc";

type Variant = "primary" | "secondary" | "ghost" | "danger" | "danger-ghost";
type Size = "xs" | "sm" | "md";

const BASE =
  "inline-flex shrink-0 cursor-pointer select-none items-center justify-center gap-1.5 whitespace-nowrap rounded-lg font-medium transition-all focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand disabled:pointer-events-none disabled:opacity-45 motion-reduce:transition-none";

const VARIANTS: Record<Variant, string> = {
  primary:
    "bg-brand font-semibold text-brand-ink shadow-[0_0_24px_rgba(151,252,228,0.14)] hover:bg-brand-hover",
  secondary: "border border-line bg-raised/90 text-fg hover:border-line-strong hover:bg-hover",
  ghost: "text-muted hover:bg-raised/80 hover:text-fg",
  danger: "bg-down font-semibold text-white hover:bg-down/85",
  "danger-ghost": "text-muted hover:bg-down/10 hover:text-down",
};

const SIZES: Record<Size, string> = { xs: "h-7 text-xs", sm: "h-8 text-[13px]", md: "h-9 text-sm" };
const PADDING: Record<Size, string> = { xs: "px-2", sm: "px-3", md: "px-4" };
const ICON_ONLY: Record<Size, string> = { xs: "w-7", sm: "w-8", md: "w-9" };

// Conflicting utilities (px-3 vs px-0) are resolved by stylesheet order, not class order, so each
// property is set exactly once.
export function buttonClass(variant: Variant = "secondary", size: Size = "md", iconOnly = false, className?: string) {
  return cn(BASE, VARIANTS[variant], SIZES[size], iconOnly ? ICON_ONLY[size] : PADDING[size], className);
}

interface CommonProps {
  variant?: Variant;
  size?: Size;
  icon?: IconName;
  children?: ReactNode;
}

interface ButtonProps extends CommonProps, Omit<ButtonHTMLAttributes<HTMLButtonElement>, "children"> {
  loading?: boolean;
}

export function Button({ variant, size = "md", icon, loading, children, className, disabled, ...props }: ButtonProps) {
  const iconSize = size === "md" ? 16 : 14;
  return (
    <button
      type="button"
      className={buttonClass(variant, size, !children, className)}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
      {...props}
    >
      {loading ? <Spinner size={iconSize} /> : icon && <Icon name={icon} size={iconSize} />}
      {children}
    </button>
  );
}

type LinkProps = CommonProps & Omit<ComponentProps<typeof Link>, "children">;

export function ButtonLink({ variant, size = "md", icon, children, className, ...props }: LinkProps) {
  return (
    <Link className={buttonClass(variant, size, !children, className)} {...props}>
      {icon && <Icon name={icon} size={size === "md" ? 16 : 14} />}
      {children}
    </Link>
  );
}
