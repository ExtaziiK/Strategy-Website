"use client";
/**
 * `/profile` — identity, builder defaults, linked sign-in methods and session control.
 *
 * Three rules shape this page:
 *  - The server profile is authoritative. Every mutation here replaces `user` with what the API
 *    returned rather than patching the copy on screen, because linking or unlinking an identity can
 *    change `is_admin` and the strategy counts as a side effect.
 *  - You can never lock yourself out. Unlink is disabled while one identity remains, so the last
 *    way into an account cannot be removed from inside it.
 *  - Preferences are the same ones the builder reads, so saving here is visible immediately on
 *    `/strategy/new`.
 */
import { useCallback, useEffect, useState } from "react";
import { GoogleSignInButton } from "@/components/auth/GoogleSignInButton";
import { UserAvatar } from "@/components/auth/UserMenu";
import { MetaMaskMark, RabbyMark, WalletGlyph } from "@/components/auth/WalletIcons";
import { Button, ButtonLink } from "@/components/ui/button";
import { Field, TextInput, CONTROL, fill } from "@/components/ui/field";
import { Icon } from "@/components/ui/icons";
import { Alert, Badge, Card, CardHeader, CoinBadge, Skeleton } from "@/components/ui/misc";
import { Segmented } from "@/components/ui/segmented";
import { useAuth } from "@/lib/auth";
import type { LinkedIdentity, UserProfile } from "@/lib/auth-types";
import { COINS, normalizeCoin, type CoinSymbol } from "@/lib/coins";
import { cn, errorMessage, formatLongDate, timeAgo, timeframeLabel } from "@/lib/format";
import { EXCHANGES } from "@/lib/types";
import { shortenAddress, useDetectedWallets, type DetectedWallet } from "@/lib/wallet";

type ExchangeName = (typeof EXCHANGES)[number]["value"];

const TIMEFRAME_PRESETS = ["1h", "2h", "4h", "6h", "12h", "1d", "3d", "1w"] as const;
const TIMEFRAME_RE = /^\d+[hdw]$/;
const BIO_LIMIT = 280;

/** The mark that matches `wallet_label`, so a row looks like the wallet it came from. */
function identityMark(identity: LinkedIdentity) {
  if (identity.provider === "google") return <Icon name="mail" size={16} />;
  const label = (identity.wallet_label ?? "").toLowerCase();
  if (label.includes("rabby")) return <RabbyMark size={18} />;
  if (label.includes("metamask")) return <MetaMaskMark size={18} />;
  return <WalletGlyph size={16} />;
}

function identityName(identity: LinkedIdentity): string {
  if (identity.provider === "google") return "Google";
  const label = (identity.wallet_label ?? "").trim();
  if (label.includes("rabby")) return "Rabby Wallet";
  if (label.includes("metamask")) return "MetaMask";
  return label ? label.replace(/\b\w/g, (c) => c.toUpperCase()) : "Wallet";
}

// ── Loading & signed-out ─────────────────────────────────────────────────────

function ProfileSkeleton() {
  return (
    <div className="space-y-6" aria-busy="true" aria-label="Loading profile">
      <Skeleton className="h-[188px] w-full rounded-2xl" />
      <div className="grid gap-6 lg:grid-cols-12">
        <div className="space-y-6 lg:col-span-7">
          <Skeleton className="h-64 w-full rounded-xl" />
          <Skeleton className="h-72 w-full rounded-xl" />
        </div>
        <div className="space-y-6 lg:col-span-5">
          <Skeleton className="h-72 w-full rounded-xl" />
          <Skeleton className="h-56 w-full rounded-xl" />
        </div>
      </div>
    </div>
  );
}

const UNLOCKS = [
  "Private saved strategies scoped to your profile",
  "Saved default coin, exchange, and timeframe pre-filled in Strategy Builder",
  "Link Google + Rabby / MetaMask wallets under one unified identity",
  "Automatic live trading bot unlock for allowlisted admin accounts",
];

function SignedOut({ onSignIn }: { onSignIn: () => void }) {
  return (
    <section className="panel-highlight relative mx-auto max-w-2xl overflow-hidden rounded-2xl border border-line bg-panel px-5 py-6 sm:px-7 sm:py-8">
      <div
        aria-hidden="true"
        className="bg-dot-matrix pointer-events-none absolute inset-0 opacity-45 [mask-image:radial-gradient(ellipse_75%_80%_at_80%_15%,#000_20%,transparent_80%)]"
      />
      <div
        aria-hidden="true"
        className="pointer-events-none absolute -right-24 -top-24 h-64 w-64 rounded-full bg-brand/[0.08] blur-3xl"
      />
      <div className="relative">
        <p className="font-mono text-[10px] font-semibold uppercase tracking-[0.18em] text-brand-soft/85">
          03 · Account
        </p>
        <h1 className="mt-1 text-2xl font-semibold tracking-tight text-fg sm:text-[28px]">Your HyperBacktest profile</h1>
        <p className="mt-1.5 max-w-xl text-sm text-muted">
          Sign-in is optional — previews stay open either way. An account adds a private workspace on top of it.
        </p>

        <ul className="mt-5 space-y-2.5">
          {UNLOCKS.map((item) => (
            <li key={item} className="flex items-start gap-2.5 text-sm text-muted">
              <Icon name="check" size={14} className="mt-[3px] shrink-0 text-brand-soft" />
              {item}
            </li>
          ))}
        </ul>

        <div className="mt-6 flex flex-wrap items-center gap-2">
          <Button variant="primary" icon="wallet" onClick={onSignIn}>
            Sign in with Wallet or Google
          </Button>
          <ButtonLink href="/" variant="secondary" icon="arrowLeft">
            Back to Strategies
          </ButtonLink>
        </div>
      </div>
    </section>
  );
}

// ── Hero ─────────────────────────────────────────────────────────────────────

function Kpi({ label, children, className }: { label: string; children: React.ReactNode; className?: string }) {
  return (
    <div className={className}>
      <dd className="flex min-h-[26px] flex-wrap items-center gap-1.5 font-mono text-base font-semibold tabular-nums text-fg">
        {children}
      </dd>
      <dt className="mt-0.5 font-mono text-[10px] uppercase tracking-[0.14em] text-faint">{label}</dt>
    </div>
  );
}

function Hero({ user }: { user: UserProfile }) {
  return (
    <section className="panel-highlight relative overflow-hidden rounded-2xl border border-line bg-panel px-5 py-5 sm:px-6 sm:py-6">
      <div
        aria-hidden="true"
        className="bg-dot-matrix pointer-events-none absolute inset-0 opacity-45 [mask-image:radial-gradient(ellipse_75%_80%_at_80%_20%,#000_20%,transparent_80%)]"
      />
      <div
        aria-hidden="true"
        className="pointer-events-none absolute -right-24 -top-24 h-64 w-64 rounded-full bg-brand/[0.08] blur-3xl"
      />

      <div className="relative flex flex-wrap items-start gap-4">
        <UserAvatar user={user} size={56} />
        <div className="min-w-0 flex-1">
          <p className="font-mono text-[10px] font-semibold uppercase tracking-[0.18em] text-brand-soft/85">
            03 · Account
          </p>
          <h1 className="mt-1 flex flex-wrap items-center gap-2.5 text-2xl font-semibold tracking-tight text-fg sm:text-[28px]">
            <span className="min-w-0 break-words">{user.display_name}</span>
            {user.is_admin ? (
              <Badge tone="brand">
                <Icon name="shield" size={10} />
                Admin
              </Badge>
            ) : (
              <Badge tone="neutral">Trader</Badge>
            )}
          </h1>
          <p className={cn("mt-1 max-w-2xl text-sm", user.bio ? "text-muted" : "text-faint")}>
            {user.bio || "No bio yet — add one below to label this workspace."}
          </p>
          <p className="mt-1.5 font-mono text-[11px] text-faint">
            Member since {user.created_at ? formatLongDate(user.created_at) : "—"}
            {user.last_login_at && ` · last sign-in ${timeAgo(user.last_login_at)}`}
          </p>
        </div>
      </div>

      <dl className="relative mt-5 grid grid-cols-2 gap-4 border-t border-line/80 pt-4 sm:grid-cols-4">
        <Kpi label="Saved Strategies">{user.stats.saved_strategies}</Kpi>
        <Kpi label="Connected Methods" className="border-l border-line/60 pl-4">
          {user.identities.length}
        </Kpi>
        <Kpi label="Default Market" className="sm:border-l sm:border-line/60 sm:pl-4">
          <CoinBadge coin={user.default_coin} />
          <span className="text-[11px] font-medium text-muted">
            {user.default_exchange} · {timeframeLabel(user.default_timeframe)}
          </span>
        </Kpi>
        <Kpi label="Bot Access" className="border-l border-line/60 pl-4">
          <span className={cn("text-[13px]", user.is_admin ? "text-brand-soft" : "text-muted")}>
            {user.is_admin ? "Admin Unlocked" : "Standard"}
          </span>
        </Kpi>
      </dl>
    </section>
  );
}

// ── Profile details ──────────────────────────────────────────────────────────

function ProfileDetailsCard({ user }: { user: UserProfile }) {
  const { updateProfile } = useAuth();
  const [displayName, setDisplayName] = useState(user.display_name);
  const [bio, setBio] = useState(user.bio);
  const [avatarUrl, setAvatarUrl] = useState(user.avatar_url ?? "");
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const trimmedName = displayName.trim();
  const canSave = trimmedName.length > 0 && bio.length <= BIO_LIMIT && !saving;

  const save = async () => {
    setSaving(true);
    setError(null);
    setSaved(false);
    try {
      await updateProfile({ display_name: trimmedName, bio, avatar_url: avatarUrl.trim() });
      setSaved(true);
    } catch (err) {
      setError(errorMessage(err, "Could not save your profile."));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card>
      <CardHeader title="Profile Details" meta="Shown in the navbar and on this page" />
      <div className="space-y-4 p-4">
        <Field label="Display name">
          <TextInput
            value={displayName}
            onChange={(e) => {
              setDisplayName(e.target.value);
              setSaved(false);
            }}
            maxLength={60}
            placeholder="Your name or handle"
            aria-invalid={trimmedName.length === 0}
          />
        </Field>

        <div>
          <label className="block min-w-0">
            <span className="mb-1.5 flex items-center justify-between gap-2 text-xs font-medium text-muted">
              Bio
              <span className={cn("font-mono text-[11px] tabular-nums", bio.length > BIO_LIMIT ? "text-down" : "text-faint")}>
                {bio.length}/{BIO_LIMIT}
              </span>
            </span>
            <textarea
              value={bio}
              onChange={(e) => {
                setBio(e.target.value);
                setSaved(false);
              }}
              rows={3}
              maxLength={BIO_LIMIT}
              placeholder="What do you trade? Which systems are you testing?"
              className={cn(CONTROL, fill(), "resize-y rounded-lg px-3 py-2 text-sm leading-6")}
            />
          </label>
        </div>

        <Field label="Avatar URL" hint="Optional https:// image link. Leave empty to use your initials tile.">
          <TextInput
            type="url"
            inputMode="url"
            value={avatarUrl}
            onChange={(e) => {
              setAvatarUrl(e.target.value);
              setSaved(false);
            }}
            placeholder="https://…"
            spellCheck={false}
          />
        </Field>

        {error && <Alert tone="error">{error}</Alert>}
        {saved && !error && (
          <Alert tone="info" className="py-2">
            Profile updated
          </Alert>
        )}

        <div className="flex items-center gap-2">
          <Button variant="primary" size="sm" icon="save" loading={saving} disabled={!canSave} onClick={() => void save()}>
            Save profile
          </Button>
        </div>
      </div>
    </Card>
  );
}

// ── Trading preferences ──────────────────────────────────────────────────────

function TradingPreferencesCard({ user }: { user: UserProfile }) {
  const { updateProfile } = useAuth();
  const [coin, setCoin] = useState<CoinSymbol>(() => normalizeCoin(user.default_coin));
  const [exchange, setExchange] = useState<ExchangeName>(
    () => (EXCHANGES.find((e) => e.value === user.default_exchange)?.value ?? "binance") as ExchangeName,
  );
  const [timeframe, setTimeframe] = useState(user.default_timeframe);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const normalizedTf = timeframe.trim().toLowerCase();
  const validTf = TIMEFRAME_RE.test(normalizedTf);

  const save = async () => {
    setSaving(true);
    setError(null);
    setSaved(false);
    try {
      await updateProfile({ default_coin: coin, default_exchange: exchange, default_timeframe: normalizedTf });
      setSaved(true);
    } catch (err) {
      setError(errorMessage(err, "Could not save your preferences."));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card>
      <CardHeader title="Trading Preferences" meta="Pre-fills every new blank strategy" />
      <div className="space-y-5 p-4">
        <div>
          <p className="mb-2 text-xs font-medium text-muted">Default coin</p>
          <div className="grid grid-cols-3 gap-1.5 sm:grid-cols-6" role="radiogroup" aria-label="Default coin">
            {COINS.map((c) => {
              const active = coin === c.symbol;
              return (
                <button
                  key={c.symbol}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  onClick={() => {
                    setCoin(c.symbol);
                    setSaved(false);
                  }}
                  title={`${c.name} · ${c.pair}`}
                  className={cn(
                    "inline-flex h-8 cursor-pointer items-center justify-center gap-1.5 rounded-lg border font-mono text-xs font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-brand",
                    active
                      ? "border-brand/40 bg-brand/[0.1] text-brand-soft"
                      : "border-line bg-raised/60 text-muted hover:border-line-strong hover:text-fg",
                  )}
                >
                  <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: c.color }} />
                  {c.symbol}
                </button>
              );
            })}
          </div>
        </div>

        <div>
          <p className="mb-2 text-xs font-medium text-muted">Default exchange</p>
          <Segmented
            label="Default exchange"
            value={exchange}
            onChange={(value) => {
              setExchange(value);
              setSaved(false);
            }}
            options={EXCHANGES.map((e) => ({ value: e.value, label: `${e.label} · ${e.fee}%` }))}
            className="flex-wrap"
          />
        </div>

        <div>
          <p className="mb-2 text-xs font-medium text-muted">Default timeframe</p>
          <div className="flex flex-wrap items-center gap-1.5" role="radiogroup" aria-label="Default timeframe">
            {TIMEFRAME_PRESETS.map((tf) => {
              const active = normalizedTf === tf;
              return (
                <button
                  key={tf}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  onClick={() => {
                    setTimeframe(tf);
                    setSaved(false);
                  }}
                  className={cn(
                    "inline-flex h-8 w-12 cursor-pointer items-center justify-center rounded-lg border font-mono text-xs font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-brand",
                    active
                      ? "border-brand/40 bg-brand/[0.1] text-brand-soft"
                      : "border-line bg-raised/60 text-muted hover:border-line-strong hover:text-fg",
                  )}
                >
                  {timeframeLabel(tf)}
                </button>
              );
            })}
          </div>
          <div className="mt-2.5 flex flex-wrap items-end gap-2">
            <Field
              label="Custom"
              className="w-32"
              error={validTf ? null : "Use a value like 1h, 8h, 1d or 2w"}
              hint="e.g. 8h, 2d, 2w"
            >
              <TextInput
                value={timeframe}
                onChange={(e) => {
                  setTimeframe(e.target.value);
                  setSaved(false);
                }}
                aria-invalid={!validTf}
                spellCheck={false}
                className="w-32 font-mono"
              />
            </Field>
          </div>
        </div>

        {error && <Alert tone="error">{error}</Alert>}
        {saved && !error && (
          <Alert tone="info" className="py-2">
            Preferences saved · new blank strategies start on {coin} {timeframeLabel(normalizedTf)}
          </Alert>
        )}

        <Button
          variant="primary"
          size="sm"
          icon="save"
          loading={saving}
          disabled={!validTf || saving}
          onClick={() => void save()}
        >
          Save preferences
        </Button>
      </div>
    </Card>
  );
}

// ── Connected accounts ───────────────────────────────────────────────────────

function ConnectedAccountsCard({ user }: { user: UserProfile }) {
  const { config, linkWallet, linkGoogle, unlinkIdentity } = useAuth();
  const { rabby, metamask, otherWallets, refresh } = useDetectedWallets();
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [copied, setCopied] = useState<string | null>(null);

  useEffect(() => {
    if (!copied) return;
    const timer = window.setTimeout(() => setCopied(null), 1600);
    return () => window.clearTimeout(timer);
  }, [copied]);

  const onlyIdentity = user.identities.length <= 1;
  const hasGoogle = user.identities.some((identity) => identity.provider === "google");

  const link = useCallback(
    async (wallet: DetectedWallet) => {
      setBusy(wallet.id);
      setError(null);
      setNotice(null);
      try {
        await linkWallet(wallet);
        setNotice(`${wallet.name} linked to this account.`);
      } catch (err) {
        setError(errorMessage(err, "Could not link that wallet."));
      } finally {
        setBusy(null);
      }
    },
    [linkWallet],
  );

  const onCredential = useCallback(
    async (credential: string) => {
      setBusy("google");
      setError(null);
      setNotice(null);
      try {
        await linkGoogle(credential);
        setNotice("Google account linked.");
      } catch (err) {
        setError(errorMessage(err, "Could not link that Google account."));
      } finally {
        setBusy(null);
      }
    },
    [linkGoogle],
  );

  const unlink = async (identity: LinkedIdentity) => {
    setBusy(identity.id);
    setError(null);
    setNotice(null);
    try {
      await unlinkIdentity(identity.id);
      setNotice(`${identityName(identity)} unlinked.`);
    } catch (err) {
      setError(errorMessage(err, "Could not unlink that sign-in method."));
    } finally {
      setBusy(null);
    }
  };

  const copy = async (address: string) => {
    try {
      await navigator.clipboard.writeText(address);
      setCopied(address);
    } catch {
      setError("Your browser blocked clipboard access — copy the address manually.");
    }
  };

  const linkTargets: { wallet: DetectedWallet | null; name: string; mark: React.ReactNode }[] = [
    { wallet: rabby, name: "Rabby", mark: <RabbyMark size={15} /> },
    { wallet: metamask, name: "MetaMask", mark: <MetaMaskMark size={15} /> },
    ...otherWallets.map((wallet) => ({ wallet, name: wallet.name, mark: <WalletGlyph size={14} /> })),
  ];

  return (
    <Card>
      <CardHeader
        title="Connected Accounts"
        meta={`${user.identities.length} linked`}
        actions={
          <Button size="xs" variant="ghost" icon="refresh" onClick={refresh} title="Rescan installed wallets">
            Rescan
          </Button>
        }
      />
      <div className="space-y-4 p-4">
        <ul className="space-y-2">
          {user.identities.map((identity) => {
            const address = identity.wallet_address;
            return (
              <li
                key={identity.id}
                className="flex items-center gap-2.5 rounded-xl border border-line bg-raised/50 px-3 py-2.5"
              >
                <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-line-strong/70 bg-canvas text-muted">
                  {identityMark(identity)}
                </span>
                <div className="min-w-0 flex-1">
                  <p className="flex items-center gap-1.5 text-[13px] font-semibold text-fg">
                    {identityName(identity)}
                  </p>
                  <p className="truncate font-mono text-[11px] text-faint" title={address ?? identity.email ?? ""}>
                    {address ? shortenAddress(address) : (identity.email ?? "—")}
                    {identity.created_at && ` · ${formatLongDate(identity.created_at)}`}
                  </p>
                </div>
                {address && (
                  <Button
                    size="xs"
                    variant="ghost"
                    icon={copied === address ? "check" : "copy"}
                    onClick={() => void copy(address)}
                    title="Copy full address"
                    aria-label={`Copy full address ${address}`}
                    className={cn("shrink-0", copied === address && "text-brand-soft")}
                  />
                )}
                <Button
                  size="xs"
                  variant="danger-ghost"
                  icon="unlink"
                  loading={busy === identity.id}
                  disabled={onlyIdentity || busy !== null}
                  onClick={() => void unlink(identity)}
                  title={
                    onlyIdentity
                      ? "Add another sign-in method before unlinking"
                      : `Unlink ${identityName(identity)}`
                  }
                  aria-label={`Unlink ${identityName(identity)}`}
                  className="shrink-0"
                />
              </li>
            );
          })}
        </ul>

        {error && <Alert tone="error">{error}</Alert>}
        {notice && !error && (
          <Alert tone="info" className="py-2">
            {notice}
          </Alert>
        )}

        <div className="space-y-2.5 border-t border-line pt-4">
          <p className="font-mono text-[10px] font-semibold uppercase tracking-[0.14em] text-faint">
            Add a sign-in method
          </p>
          <div className="flex flex-wrap gap-1.5">
            {linkTargets.map(({ wallet, name, mark }) => (
              <button
                key={wallet?.id ?? name}
                type="button"
                disabled={busy !== null || !wallet}
                onClick={() => wallet && void link(wallet)}
                title={wallet ? `Link ${name} to this account` : `${name} is not installed in this browser`}
                className={cn(
                  "inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-lg border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-brand disabled:cursor-not-allowed disabled:opacity-45",
                  busy === wallet?.id
                    ? "border-brand/45 bg-brand/[0.09] text-brand-soft"
                    : "border-line bg-raised/60 text-muted hover:border-line-strong hover:text-fg",
                )}
              >
                {mark}
                Link {name}
              </button>
            ))}
          </div>
          <GoogleSignInButton
            clientId={config?.google_client_id ?? null}
            enabled={Boolean(config?.google_enabled)}
            onCredential={onCredential}
            disabled={busy !== null}
            mode="link"
          />
          {hasGoogle && (
            <p className="text-[11px] leading-5 text-faint">
              A Google account is already linked — signing in again links an additional Google identity.
            </p>
          )}
        </div>
      </div>
    </Card>
  );
}

// ── Workspace & security ─────────────────────────────────────────────────────

function WorkspaceSecurityCard({ user }: { user: UserProfile }) {
  const { claimLegacyStrategies, logout, logoutAll } = useAuth();
  const [claiming, setClaiming] = useState(false);
  const [claimError, setClaimError] = useState<string | null>(null);
  const [claimed, setClaimed] = useState<number | null>(null);
  const [confirmAll, setConfirmAll] = useState(false);
  const [signingOut, setSigningOut] = useState(false);

  const legacy = user.stats.legacy_strategies;

  const claim = async () => {
    setClaiming(true);
    setClaimError(null);
    try {
      setClaimed(await claimLegacyStrategies());
    } catch (err) {
      setClaimError(errorMessage(err, "Could not claim the legacy strategies."));
    } finally {
      setClaiming(false);
    }
  };

  const endSession = async (everywhere: boolean) => {
    setSigningOut(true);
    await (everywhere ? logoutAll() : logout());
    setSigningOut(false);
  };

  return (
    <Card>
      <CardHeader title="Workspace &amp; Security" />
      <div className="space-y-4 p-4">
        <div
          className={cn(
            "rounded-xl border px-3 py-2.5",
            user.is_admin ? "border-brand/30 bg-brand/[0.06]" : "border-line bg-raised/50",
          )}
        >
          <div className="flex flex-wrap items-center gap-2">
            <Icon name="shield" size={15} className={user.is_admin ? "text-brand-soft" : "text-faint"} />
            <p className="text-[13px] font-semibold text-fg">Live bot access</p>
            {user.is_admin ? (
              <Badge tone="brand" className="ml-auto">
                Live bot controls unlocked
              </Badge>
            ) : (
              <Badge tone="neutral" className="ml-auto">
                Standard access
              </Badge>
            )}
          </div>
          {user.is_admin ? (
            <div className="mt-2">
              <ButtonLink href="/bots" size="xs" variant="secondary" icon="bot">
                Open Trading Bots
              </ButtonLink>
            </div>
          ) : (
            <p className="mt-1.5 text-[11px] leading-5 text-faint">
              Standard access · enter <code className="rounded bg-raised px-1 py-0.5 text-[10px]">BOT_API_SECRET</code>{" "}
              on <span className="font-mono">/bots</span>, or add your email/wallet to{" "}
              <span className="font-mono">AUTH_ADMIN_EMAILS</span> / <span className="font-mono">AUTH_ADMIN_WALLETS</span>.
            </p>
          )}
        </div>

        {legacy > 0 && claimed === null && (
          <div className="rounded-xl border border-warn/30 bg-warn/[0.06] px-3 py-2.5">
            <p className="text-[13px] font-semibold text-warn">
              {legacy} legacy {legacy === 1 ? "strategy" : "strategies"} without an owner
            </p>
            <p className="mt-1 text-[11px] leading-5 text-muted">
              Saved before sign-in existed, so they are visible to everyone. Claiming moves them into this account.
            </p>
            {claimError && <p className="mt-1.5 text-[11px] text-down">{claimError}</p>}
            <Button
              size="xs"
              variant="secondary"
              icon="key"
              loading={claiming}
              onClick={() => void claim()}
              className="mt-2"
            >
              Claim {legacy} legacy {legacy === 1 ? "strategy" : "strategies"}
            </Button>
          </div>
        )}
        {claimed !== null && (
          <Alert tone="info" className="py-2">
            Claimed {claimed} {claimed === 1 ? "strategy" : "strategies"} into this account.
          </Alert>
        )}

        <div className="space-y-2 border-t border-line pt-4">
          <p className="font-mono text-[10px] font-semibold uppercase tracking-[0.14em] text-faint">Session</p>
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" variant="secondary" icon="logout" loading={signingOut} onClick={() => void endSession(false)}>
              Sign out
            </Button>
            {!confirmAll ? (
              <Button size="sm" variant="danger-ghost" icon="power" onClick={() => setConfirmAll(true)}>
                Sign out all devices
              </Button>
            ) : (
              <span className="inline-flex items-center gap-1.5">
                <Button size="sm" variant="ghost" onClick={() => setConfirmAll(false)}>
                  Cancel
                </Button>
                <Button size="sm" variant="danger" icon="power" loading={signingOut} onClick={() => void endSession(true)}>
                  Confirm · revoke every session
                </Button>
              </span>
            )}
          </div>
          <p className="text-[11px] leading-5 text-faint">
            Signing out all devices revokes every session token issued to this account, everywhere.
          </p>
        </div>
      </div>
    </Card>
  );
}

// ── Page ─────────────────────────────────────────────────────────────────────

function SignedIn({ user }: { user: UserProfile }) {
  return (
    <div className="space-y-6">
      <Hero user={user} />
      <div className="grid gap-6 lg:grid-cols-12">
        <div className="space-y-6 lg:col-span-7">
          <ProfileDetailsCard user={user} />
          <TradingPreferencesCard user={user} />
        </div>
        <div className="space-y-6 lg:col-span-5">
          <ConnectedAccountsCard user={user} />
          <WorkspaceSecurityCard user={user} />
        </div>
      </div>
    </div>
  );
}

export default function ProfilePage() {
  const { user, loading, openAuthModal } = useAuth();
  if (loading && !user) return <ProfileSkeleton />;
  if (!user) return <SignedOut onSignIn={openAuthModal} />;
  // Keyed on the account: switching users reseeds every form from the new profile with no effect.
  return <SignedIn key={user.id} user={user} />;
}
