"use client";
/**
 * The sign-in dialog, rendered once by `AuthProvider` so any page can call `openAuthModal()`.
 *
 * Wallet first, Google second: signing in with Rabby or MetaMask is a single `personal_sign` that
 * costs no gas and cannot move funds, which is worth saying out loud on the card itself. A wallet
 * that is not installed still gets a row — with an Install link instead of a Detected pill — so the
 * two named wallets never silently vanish from a fresh browser.
 *
 * The dialog body mounts only while the modal is open, so EIP-6963 discovery re-runs on every open
 * and a wallet installed mid-session shows up without a reload.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { Icon } from "@/components/ui/icons";
import { Alert, Badge, Spinner } from "@/components/ui/misc";
import { useAuth } from "@/lib/auth";
import { cn, errorMessage } from "@/lib/format";
import {
  METAMASK_INSTALL_URL,
  RABBY_INSTALL_URL,
  useDetectedWallets,
  type DetectedWallet,
} from "@/lib/wallet";
import { GoogleSignInButton } from "./GoogleSignInButton";
import { MetaMaskMark, RabbyMark, WalletGlyph } from "./WalletIcons";

/**
 * One wallet row.
 *
 * The install link is a *sibling* of the button rather than a child: an anchor inside a button is
 * invalid HTML and unreachable by keyboard. The button stays clickable even when nothing was
 * detected, because a wallet can inject itself a moment after the modal opens.
 */
function WalletOption({
  name,
  subtext,
  mark,
  detected,
  installUrl,
  signing,
  disabled,
  onSelect,
}: {
  name: string;
  subtext: string;
  mark: React.ReactNode;
  detected: boolean;
  installUrl?: string;
  signing: boolean;
  disabled: boolean;
  onSelect: () => void;
}) {
  return (
    <div
      className={cn(
        "flex items-stretch overflow-hidden rounded-xl border bg-raised/60 transition-colors",
        signing ? "border-brand/45 bg-brand/[0.06]" : "border-line hover:border-brand/35 hover:bg-raised",
      )}
    >
      <button
        type="button"
        onClick={onSelect}
        disabled={disabled}
        aria-busy={signing || undefined}
        className="flex min-w-0 flex-1 cursor-pointer items-center gap-3 px-3 py-3 text-left transition-colors focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-brand disabled:cursor-not-allowed disabled:opacity-55"
      >
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-line-strong/70 bg-canvas text-muted">
          {mark}
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[13px] font-semibold text-fg">{name}</span>
          <span className="block truncate text-[11px] text-faint">
            {signing ? "Waiting for wallet signature…" : subtext}
          </span>
        </span>
        {signing ? (
          <Spinner size={15} className="shrink-0 text-brand" />
        ) : detected ? (
          <Badge tone="brand" className="shrink-0">
            Detected
          </Badge>
        ) : (
          <Icon name="chevronRight" size={14} className="shrink-0 text-faint" />
        )}
      </button>
      {!detected && installUrl && (
        <a
          href={installUrl}
          target="_blank"
          rel="noreferrer noopener"
          title={`Install ${name}`}
          className="flex shrink-0 items-center gap-1 border-l border-line px-3 font-mono text-[11px] font-medium text-muted transition-colors hover:bg-hover hover:text-brand-soft focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-brand"
        >
          Install
          <Icon name="external" size={11} />
        </a>
      )}
    </div>
  );
}

function AuthDialog({ onClose }: { onClose: () => void }) {
  const { config, signInWithWallet, signInWithGoogle } = useAuth();
  const { rabby, metamask, otherWallets, refresh } = useDetectedWallets();
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const card = useRef<HTMLDivElement | null>(null);
  const busy = pending !== null;

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    // Freeze the page behind the dialog so a long strategy list cannot scroll under it.
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    card.current?.focus();
    return () => {
      window.removeEventListener("keydown", onKey);
      document.body.style.overflow = previous;
    };
  }, [onClose]);

  const signIn = useCallback(
    async (wallet: DetectedWallet) => {
      setPending(wallet.id);
      setError(null);
      try {
        await signInWithWallet(wallet);
      } catch (err) {
        setError(errorMessage(err, "Wallet sign-in failed."));
      } finally {
        setPending(null);
      }
    },
    [signInWithWallet],
  );

  const onCredential = useCallback(
    async (credential: string) => {
      setPending("google");
      setError(null);
      try {
        await signInWithGoogle(credential);
      } catch (err) {
        setError(errorMessage(err, "Google sign-in failed."));
      } finally {
        setPending(null);
      }
    },
    [signInWithGoogle],
  );

  /** A wallet that never announced itself is still worth a click; fall back to window.ethereum. */
  const fallbackWallet = (label: "rabby" | "metamask", name: string): DetectedWallet | null => {
    const injected = typeof window === "undefined" ? undefined : window.ethereum;
    return injected ? { id: label, label, name, rdns: null, provider: injected } : null;
  };

  const chooseRabby = () => {
    const wallet = rabby ?? fallbackWallet("rabby", "Rabby Wallet");
    if (wallet) void signIn(wallet);
    else setError("Rabby was not detected in this browser. Install it, then reopen this dialog.");
  };

  const chooseMetaMask = () => {
    const wallet = metamask ?? fallbackWallet("metamask", "MetaMask");
    if (wallet) void signIn(wallet);
    else setError("MetaMask was not detected in this browser. Install it, then reopen this dialog.");
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-canvas/75 px-4 py-8 backdrop-blur-md sm:items-center"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        ref={card}
        role="dialog"
        aria-modal="true"
        aria-labelledby="auth-modal-title"
        tabIndex={-1}
        className="panel-highlight w-full max-w-md overflow-hidden rounded-2xl border border-line-strong bg-panel shadow-2xl outline-none"
      >
        {/* Obsidian-emerald dot-matrix banner, matching the Dashboard and Bots headers */}
        <div className="relative overflow-hidden border-b border-line px-5 py-4">
          <div
            aria-hidden="true"
            className="bg-dot-matrix pointer-events-none absolute inset-0 opacity-50 [mask-image:radial-gradient(ellipse_70%_85%_at_78%_12%,#000_20%,transparent_80%)]"
          />
          <div
            aria-hidden="true"
            className="pointer-events-none absolute -right-16 -top-20 h-48 w-48 rounded-full bg-brand/[0.1] blur-3xl"
          />
          <button
            type="button"
            onClick={onClose}
            aria-label="Close sign-in dialog"
            className="absolute right-3 top-3 z-10 inline-flex h-7 w-7 cursor-pointer items-center justify-center rounded-lg border border-transparent text-faint transition-colors hover:border-line hover:bg-raised hover:text-fg focus-visible:outline-2 focus-visible:outline-brand"
          >
            <Icon name="x" size={14} />
          </button>
          <div className="relative pr-8">
            <p className="font-mono text-[10px] font-semibold uppercase tracking-[0.18em] text-brand-soft/85">
              00 · Self-Custodial Access
            </p>
            <h2 id="auth-modal-title" className="mt-1 text-lg font-semibold tracking-tight text-fg">
              Sign in to HyperBacktest
            </h2>
            <p className="mt-1.5 text-xs leading-5 text-muted">
              Save private strategies, sync trading defaults, and unlock admin bot controls. Wallet sign-in is gasless
              and never moves funds.
            </p>
          </div>
        </div>

        <div className="space-y-4 px-5 py-5">
          {error && <Alert tone="error">{error}</Alert>}

          <section className="space-y-2">
            <div className="flex items-center justify-between gap-2">
              <h3 className="font-mono text-[10px] font-semibold uppercase tracking-[0.14em] text-faint">
                Crypto Wallet · SIWE
              </h3>
              <button
                type="button"
                onClick={refresh}
                disabled={busy}
                className="inline-flex cursor-pointer items-center gap-1 rounded font-mono text-[10px] uppercase tracking-wider text-faint transition-colors hover:text-brand-soft focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand disabled:cursor-not-allowed disabled:opacity-50"
              >
                <Icon name="refresh" size={10} />
                Rescan
              </button>
            </div>

            <WalletOption
              name="Rabby Wallet"
              subtext={rabby ? "Click to sign in" : "Recommended EVM wallet"}
              mark={<RabbyMark />}
              detected={Boolean(rabby)}
              installUrl={RABBY_INSTALL_URL}
              signing={pending === (rabby?.id ?? "rabby")}
              disabled={busy}
              onSelect={chooseRabby}
            />
            <WalletOption
              name="MetaMask"
              subtext="Browser extension wallet"
              mark={<MetaMaskMark />}
              detected={Boolean(metamask)}
              installUrl={METAMASK_INSTALL_URL}
              signing={pending === (metamask?.id ?? "metamask")}
              disabled={busy}
              onSelect={chooseMetaMask}
            />

            {otherWallets.length > 0 && (
              <div className="pt-1">
                <p className="mb-1.5 font-mono text-[10px] uppercase tracking-[0.14em] text-faint">
                  Other detected wallets
                </p>
                <div className="flex flex-wrap gap-1.5">
                  {otherWallets.map((wallet) => (
                    <button
                      key={wallet.id}
                      type="button"
                      onClick={() => void signIn(wallet)}
                      disabled={busy}
                      className={cn(
                        "inline-flex h-8 max-w-full cursor-pointer items-center gap-1.5 rounded-lg border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-brand disabled:cursor-not-allowed disabled:opacity-55",
                        pending === wallet.id
                          ? "border-brand/45 bg-brand/[0.09] text-brand-soft"
                          : "border-line bg-raised/60 text-muted hover:border-line-strong hover:text-fg",
                      )}
                    >
                      {pending === wallet.id ? <Spinner size={12} /> : <WalletGlyph size={13} />}
                      <span className="truncate">{wallet.name}</span>
                    </button>
                  ))}
                </div>
              </div>
            )}
          </section>

          <div className="flex items-center gap-3" aria-hidden="true">
            <span className="h-px flex-1 bg-line" />
            <span className="font-mono text-[10px] uppercase tracking-[0.14em] text-faint">or continue with Google</span>
            <span className="h-px flex-1 bg-line" />
          </div>

          <GoogleSignInButton
            clientId={config?.google_client_id ?? null}
            enabled={Boolean(config?.google_enabled)}
            onCredential={onCredential}
            disabled={busy}
          />

          <p className="text-center text-[11px] leading-5 text-faint">
            Optional sign-in · Backtest previews stay open without an account.
          </p>
        </div>
      </div>
    </div>
  );
}

export function AuthModal() {
  const { modalOpen, closeAuthModal } = useAuth();
  if (!modalOpen) return null;
  return <AuthDialog onClose={closeAuthModal} />;
}
