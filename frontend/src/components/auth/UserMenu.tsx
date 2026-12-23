"use client";
/**
 * The navbar's identity control: a sign-in button, or who you are and what that unlocks.
 *
 * Avatars are user-supplied URLs, so every one of them has a deterministic fallback derived from
 * the account id — a broken or blocked image degrades to initials on a stable emerald tile instead
 * of an empty box, and the tile is the same colour on every device for the same account.
 */
import Link from "next/link";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { Icon } from "@/components/ui/icons";
import { Badge, Skeleton } from "@/components/ui/misc";
import { useAuth } from "@/lib/auth";
import type { UserProfile } from "@/lib/auth-types";
import { cn } from "@/lib/format";
import { routes } from "@/lib/routes";
import { shortenAddress } from "@/lib/wallet";

type AvatarUser = Pick<UserProfile, "id" | "display_name" | "avatar_url">;

/** Two letters that actually identify the account — including `0xAb…` wallet display names. */
function initialsOf(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "··";
  if (parts.length > 1) return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
  const word = parts[0].replace(/^0x/i, "");
  return (word.slice(0, 2) || parts[0].slice(0, 2)).toUpperCase();
}

/** FNV-1a: small, stable across reloads and devices, which is all the tile colour needs. */
function hashOf(value: string): number {
  let hash = 0x811c9dc5;
  for (let i = 0; i < value.length; i += 1) {
    hash ^= value.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193);
  }
  return Math.abs(hash);
}

/** Emerald-through-teal only, so no account ever lands outside the palette. */
function tileStyle(seed: string): React.CSSProperties {
  const hue = 138 + (hashOf(seed) % 52);
  return {
    backgroundImage: `linear-gradient(135deg, hsl(${hue} 62% 30%), hsl(${hue + 14} 55% 15%))`,
  };
}

export function UserAvatar({
  user,
  size = 22,
  className,
}: {
  user: AvatarUser;
  size?: number;
  className?: string;
}) {
  // Remembering *which* URL failed means a later profile edit gets a fresh attempt.
  const [brokenUrl, setBrokenUrl] = useState<string | null>(null);
  const url = user.avatar_url?.trim() || null;
  const showImage = Boolean(url) && brokenUrl !== url;

  if (showImage && url) {
    return (
      /* eslint-disable-next-line @next/next/no-img-element */
      <img
        src={url}
        alt=""
        width={size}
        height={size}
        referrerPolicy="no-referrer"
        onError={() => setBrokenUrl(url)}
        className={cn("shrink-0 rounded-full border border-line-strong/80 object-cover", className)}
        style={{ width: size, height: size }}
      />
    );
  }

  return (
    <span
      aria-hidden="true"
      style={{ ...tileStyle(user.id || user.display_name), width: size, height: size }}
      className={cn(
        "inline-flex shrink-0 select-none items-center justify-center rounded-full border border-brand/25 font-mono font-semibold uppercase leading-none text-brand-soft",
        className,
      )}
    >
      <span style={{ fontSize: Math.max(9, Math.round(size * 0.38)) }}>{initialsOf(user.display_name)}</span>
    </span>
  );
}

/** The email or wallet address that proves which account this is. */
function identityLine(user: UserProfile): string {
  if (user.email) return user.email;
  const wallet = user.identities.find((identity) => identity.wallet_address)?.wallet_address;
  return wallet ? shortenAddress(wallet) : "Signed in";
}

export function UserMenu() {
  const { user, loading, openAuthModal, logout } = useAuth();
  const [open, setOpen] = useState(false);
  const wrapper = useRef<HTMLDivElement | null>(null);
  const menuId = useId();

  const close = useCallback(() => setOpen(false), []);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent) => {
      if (!wrapper.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    window.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [open]);

  if (loading && !user) {
    return <Skeleton className="h-8 w-[76px] shrink-0 rounded-lg" />;
  }

  if (!user) {
    return (
      <button
        type="button"
        onClick={openAuthModal}
        className="inline-flex h-8 shrink-0 cursor-pointer items-center gap-1.5 rounded-lg border border-brand/30 bg-brand/[0.10] px-3 text-[13px] font-medium text-brand-soft transition-colors hover:bg-brand/[0.18] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand"
      >
        <Icon name="user" size={13} />
        Sign in
      </button>
    );
  }

  const itemClass =
    "flex w-full cursor-pointer items-center gap-2 px-3 py-2 text-left text-[13px] text-muted transition-colors hover:bg-raised hover:text-fg focus-visible:bg-raised focus-visible:text-fg focus-visible:outline-none";

  return (
    <div ref={wrapper} className="relative shrink-0">
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        title={`${user.display_name} · ${identityLine(user)}`}
        className={cn(
          "inline-flex h-8 max-w-[168px] cursor-pointer items-center gap-1.5 rounded-lg border px-1.5 text-[13px] font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand sm:px-2",
          open ? "border-brand/35 bg-brand/[0.1] text-fg" : "border-line bg-panel/80 text-muted hover:border-line-strong hover:text-fg",
        )}
      >
        <UserAvatar user={user} size={22} />
        <span className="hidden min-w-0 max-w-[96px] truncate sm:inline">{user.display_name}</span>
        {user.is_admin && (
          <span
            aria-hidden="true"
            title="Admin account"
            className="hidden h-1.5 w-1.5 shrink-0 rounded-full bg-brand sm:inline-block"
          />
        )}
        <Icon name="chevronDown" size={12} className={cn("shrink-0 text-faint transition-transform", open && "rotate-180")} />
      </button>

      {open && (
        <div
          id={menuId}
          role="menu"
          aria-label="Account"
          className="panel-highlight absolute right-0 top-[calc(100%+6px)] z-50 w-60 overflow-hidden rounded-xl border border-line-strong bg-panel shadow-2xl"
        >
          <div className="border-b border-line px-3 py-2.5">
            <div className="flex items-center gap-2">
              <UserAvatar user={user} size={30} />
              <div className="min-w-0 flex-1">
                <p className="truncate text-[13px] font-semibold text-fg">{user.display_name}</p>
                <p className="truncate font-mono text-[10px] text-faint">{identityLine(user)}</p>
              </div>
            </div>
            {user.is_admin && (
              <Badge tone="brand" className="mt-2">
                <Icon name="shield" size={10} />
                Admin
              </Badge>
            )}
          </div>

          <Link href={routes.profile} role="menuitem" onClick={close} className={itemClass}>
            <Icon name="user" size={14} className="shrink-0 text-faint" />
            Profile &amp; Preferences
          </Link>
          <Link href="/bots" role="menuitem" onClick={close} className={itemClass}>
            <Icon name="bot" size={14} className="shrink-0 text-faint" />
            <span className="flex-1">Trading Bots</span>
            {user.is_admin && (
              <Badge tone="brand" className="shrink-0 text-[10px]">
                Admin unlocked
              </Badge>
            )}
          </Link>

          <div className="h-px bg-line" />

          <button
            type="button"
            role="menuitem"
            onClick={() => {
              close();
              void logout();
            }}
            className={cn(itemClass, "hover:bg-down/10 hover:text-down")}
          >
            <Icon name="logout" size={14} className="shrink-0 text-faint" />
            Sign out
          </button>
        </div>
      )}
    </div>
  );
}
