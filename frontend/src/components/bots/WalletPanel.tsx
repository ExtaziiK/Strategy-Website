"use client";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Field, TextInput } from "@/components/ui/field";
import { Icon } from "@/components/ui/icons";
import { Alert, Badge, Card, CardHeader } from "@/components/ui/misc";
import { Segmented } from "@/components/ui/segmented";
import { botApi } from "@/lib/api";
import type { AccountSnapshot, HyperliquidNetwork, WalletsResponse } from "@/lib/bot-types";
import { cn, errorMessage, formatPrice, formatSignedUsd, formatUsd } from "@/lib/format";

const NETWORK_OPTIONS = [
  { value: "testnet" as const, label: "Testnet" },
  { value: "mainnet" as const, label: "Mainnet" },
];

export function WalletPanel({
  token,
  wallets,
  canConfigureLive,
  onUpdated,
}: {
  token: string | null;
  wallets: WalletsResponse | null;
  canConfigureLive: boolean;
  onUpdated: (w: WalletsResponse) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const [network, setNetwork] = useState<HyperliquidNetwork>("testnet");
  const [accountAddress, setAccountAddress] = useState("");
  const [privateKey, setPrivateKey] = useState("");
  const [confirmMainnet, setConfirmMainnet] = useState(false);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState<HyperliquidNetwork | null>(null);
  const [removing, setRemoving] = useState<HyperliquidNetwork | null>(null);
  const [snapshot, setSnapshot] = useState<AccountSnapshot | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const testNetwork = async (net: HyperliquidNetwork) => {
    setTesting(net);
    setError(null);
    setNotice(null);
    try {
      const snap = await botApi.testWallet(token, net);
      setSnapshot(snap);
    } catch (err) {
      setSnapshot(null);
      setError(errorMessage(err, `Could not reach Hyperliquid ${net}.`));
    } finally {
      setTesting(null);
    }
  };

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);
    if (!accountAddress.trim() || !privateKey.trim()) {
      setError("Enter both your main Hyperliquid wallet address and the trade-only API private key.");
      return;
    }
    if (network === "mainnet" && !confirmMainnet) {
      setError("Confirm that you understand Mainnet executes real trades before saving.");
      return;
    }
    setSaving(true);
    try {
      const updated = await botApi.saveWallet(token, {
        network,
        account_address: accountAddress.trim(),
        api_private_key: privateKey.trim(),
        confirm_mainnet: network === "mainnet" ? confirmMainnet : false,
      });
      onUpdated(updated);
      setAccountAddress("");
      setPrivateKey("");
      setConfirmMainnet(false);
      setNotice(`Saved encrypted Hyperliquid ${network} API wallet.`);
    } catch (err) {
      setError(errorMessage(err, "Could not save wallet credentials."));
    } finally {
      setSaving(false);
    }
  };

  const remove = async (net: HyperliquidNetwork) => {
    setRemoving(net);
    setError(null);
    setNotice(null);
    try {
      const updated = await botApi.deleteWallet(token, net);
      onUpdated(updated);
      if (snapshot?.network === net) setSnapshot(null);
      setNotice(`Removed stored ${net} API wallet.`);
    } catch (err) {
      setError(errorMessage(err, "Could not remove wallet."));
    } finally {
      setRemoving(null);
    }
  };

  const renderStatus = (net: HyperliquidNetwork) => {
    const st = wallets?.[net];
    const isConfigured = Boolean(st?.configured);
    return (
      <div key={net} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-canvas/50 px-3 py-2.5">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span className="text-xs font-semibold capitalize text-fg">{net}</span>
            {isConfigured ? (
              <Badge tone={net === "mainnet" ? "warn" : "up"}>
                {st?.source === "env" ? "Env wallet" : "Encrypted vault"}
              </Badge>
            ) : (
              <Badge tone="neutral">Not connected</Badge>
            )}
          </div>
          {isConfigured && (
            <p className="mt-1 text-xs tabular-nums text-muted">
              Account {st?.account_address_masked ?? "—"} · Agent {st?.agent_address_masked ?? "—"}
            </p>
          )}
        </div>
        <div className="flex items-center gap-1.5">
          {isConfigured && canConfigureLive && (
            <Button
              size="xs"
              variant="secondary"
              icon="refresh"
              loading={testing === net}
              onClick={() => testNetwork(net)}
            >
              Test
            </Button>
          )}
          {st?.source === "vault" && canConfigureLive && (
            <Button
              size="xs"
              variant="danger-ghost"
              icon="trash"
              loading={removing === net}
              onClick={() => remove(net)}
              title={`Remove stored ${net} API wallet`}
            />
          )}
        </div>
      </div>
    );
  };

  return (
    <Card>
      <CardHeader
        title={
          <span className="inline-flex items-center gap-2">
            <Icon name="shield" size={15} className="text-brand-soft" />
            Hyperliquid API Wallet
          </span>
        }
        meta="Trade-only API Agent wallet — can place orders, never withdraw funds"
        actions={
          <Button size="xs" variant="secondary" onClick={() => setExpanded((v) => !v)}>
            {expanded ? "Hide setup" : "Configure wallet"}
          </Button>
        }
      />

      <div className="space-y-3 p-4">
        {/* Intel.trade-inspired self-custodial architecture diagram */}
        <div className="bg-dot-matrix relative overflow-hidden rounded-xl border border-line bg-canvas/85 p-3.5">
          <div
            aria-hidden="true"
            className="pointer-events-none absolute inset-0 bg-[radial-gradient(ellipse_60%_70%_at_50%_0%,rgba(151,252,228,0.09),transparent_70%)]"
          />
          <div className="relative grid items-center gap-2 sm:grid-cols-[1fr_auto_1fr_auto_1fr]">
            <div className="rounded-lg border border-line bg-panel/90 px-3 py-2">
              <p className="font-mono text-[10px] uppercase tracking-wider text-faint">Self-custody</p>
              <p className="mt-0.5 text-xs font-semibold text-fg">Your Main Wallet</p>
              <p className="text-[11px] text-muted">Holds USDC &amp; signs withdrawals</p>
            </div>
            <span className="hidden font-mono text-xs text-brand-soft/60 sm:inline">···→</span>
            <div className="rounded-lg border border-brand/30 bg-brand/[0.06] px-3 py-2">
              <p className="font-mono text-[10px] uppercase tracking-wider text-brand-soft">Fernet Vault</p>
              <p className="mt-0.5 text-xs font-semibold text-fg">API Agent Key</p>
              <p className="text-[11px] text-muted">Trade-only · cannot withdraw</p>
            </div>
            <span className="hidden font-mono text-xs text-brand-soft/60 sm:inline">···→</span>
            <div className="rounded-lg border border-line bg-panel/90 px-3 py-2">
              <p className="font-mono text-[10px] uppercase tracking-wider text-faint">Execution</p>
              <p className="mt-0.5 text-xs font-semibold text-fg">Hyperliquid Perps</p>
              <p className="text-[11px] text-muted">BTC · ETH · SOL · DOGE · HYPE · XMR</p>
            </div>
          </div>
        </div>

        <div className="grid gap-2.5 sm:grid-cols-2">
          {renderStatus("testnet")}
          {renderStatus("mainnet")}
        </div>

        {snapshot && (
          <div className="rounded-lg border border-up/25 bg-up/[0.05] px-3.5 py-2.5 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-semibold capitalize text-up">
                Hyperliquid {snapshot.network} connected
              </span>
              <span className="tabular-nums text-muted">
                {snapshot.coin ?? "BTC"} mid ${formatPrice(snapshot.btc_mid_price)}
              </span>
            </div>
            <div className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-4 tabular-nums">
              <div>
                <p className="text-xs text-muted">Account value</p>
                <p className="font-medium text-fg">{formatUsd(snapshot.account_value_usd)}</p>
              </div>
              <div>
                <p className="text-xs text-muted">Withdrawable</p>
                <p className="font-medium text-fg">{formatUsd(snapshot.withdrawable_usd)}</p>
              </div>
              <div>
                <p className="text-xs text-muted">Open {snapshot.coin ?? "BTC"} position</p>
                <p className="font-medium text-fg">
                  {snapshot.position
                    ? `${snapshot.position.side.toUpperCase()} ${snapshot.position.size_btc} ${snapshot.coin ?? "BTC"}`
                    : "Flat"}
                </p>
              </div>
              <div>
                <p className="text-xs text-muted">Unrealized P&amp;L</p>
                <p
                  className={cn(
                    "font-medium",
                    snapshot.position
                      ? snapshot.position.unrealized_pnl_usd >= 0
                        ? "text-up"
                        : "text-down"
                      : "text-muted",
                  )}
                >
                  {snapshot.position ? formatSignedUsd(snapshot.position.unrealized_pnl_usd) : "—"}
                </p>
              </div>
            </div>
          </div>
        )}

        {error && <Alert tone="error">{error}</Alert>}
        {notice && <Alert tone="info">{notice}</Alert>}

        {expanded && (
          <div className="border-t border-line pt-3.5">
            {!canConfigureLive ? (
              <Alert tone="warn" title="Live credentials require BOT_API_SECRET">
                Configure <code className="rounded bg-raised px-1 py-0.5 text-xs">BOT_API_SECRET</code> on the backend
                server and unlock this page before storing Testnet or Mainnet API wallets. Paper bots work without a
                wallet.
              </Alert>
            ) : (
              <form onSubmit={save} className="space-y-3">
                <p className="text-xs leading-5 text-muted">
                  Open your Hyperliquid API page (
                  <a
                    href="https://app.hyperliquid.xyz/API"
                    target="_blank"
                    rel="noreferrer"
                    className="text-brand-soft underline underline-offset-2 hover:text-white"
                  >
                    app.hyperliquid.xyz/API
                  </a>
                  {" "}or{" "}
                  <a
                    href="https://app.hyperliquid-testnet.xyz/API"
                    target="_blank"
                    rel="noreferrer"
                    className="text-brand-soft underline underline-offset-2 hover:text-white"
                  >
                    Testnet
                  </a>
                  ). Keys are encrypted at rest with Fernet and never returned to the browser.
                </p>

                {/* Two different 0x values, one popup: the single thing beginners get wrong here. */}
                <ol className="space-y-2 rounded-lg border border-brand/25 bg-brand/[0.05] px-3.5 py-3">
                  <li className="flex gap-2.5">
                    <span className="mt-px inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-brand/40 bg-brand/15 text-[11px] font-semibold text-brand-soft">
                      1
                    </span>
                    <p className="text-xs leading-5 text-muted">
                      <strong className="font-semibold text-fg">Main Account Address</strong> — your public{" "}
                      <code className="rounded bg-raised px-1 py-0.5 text-[11px] text-fg">0x…</code> wallet address,
                      shown in the <strong className="font-medium text-fg">top-right corner</strong> of Hyperliquid.
                      This is the account that holds your USDC. It is <em>not</em> the agent address.
                    </p>
                  </li>
                  <li className="flex gap-2.5">
                    <span className="mt-px inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-brand/40 bg-brand/15 text-[11px] font-semibold text-brand-soft">
                      2
                    </span>
                    <p className="text-xs leading-5 text-muted">
                      <strong className="font-semibold text-fg">API Agent Private Key</strong> — click{" "}
                      <strong className="font-medium text-fg">Generate → Authorize API Wallet</strong> on Hyperliquid
                      and paste the 64-character private key shown once in the popup. It is trade-only and{" "}
                      <strong className="font-medium text-fg">cannot withdraw</strong> your funds.
                    </p>
                  </li>
                </ol>

                <div className="max-w-xs">
                  <Segmented
                    label="Target Hyperliquid network"
                    value={network}
                    onChange={(v) => {
                      setNetwork(v);
                      setConfirmMainnet(false);
                    }}
                    options={NETWORK_OPTIONS}
                  />
                </div>

                <div className="grid gap-3 md:grid-cols-2">
                  <Field
                    label="1 · Main Account Address"
                    hint="The public 0x address in Hyperliquid's top-right corner — holds your USDC"
                  >
                    <TextInput
                      value={accountAddress}
                      onChange={(e) => setAccountAddress(e.target.value)}
                      placeholder="0x… (your main wallet, 42 characters)"
                      autoComplete="off"
                      spellCheck={false}
                    />
                  </Field>
                  <Field
                    label="2 · API Agent Private Key"
                    hint="The 64-character key from the Authorize API Wallet popup — trade-only, cannot withdraw"
                  >
                    <TextInput
                      type="password"
                      value={privateKey}
                      onChange={(e) => setPrivateKey(e.target.value)}
                      placeholder="0x… (64 hex characters)"
                      autoComplete="new-password"
                      spellCheck={false}
                    />
                  </Field>
                </div>

                {network === "mainnet" && (
                  <label className="flex cursor-pointer items-start gap-2.5 rounded-lg border border-warn/30 bg-warn/[0.06] px-3 py-2 text-xs text-fg">
                    <input
                      type="checkbox"
                      checked={confirmMainnet}
                      onChange={(e) => setConfirmMainnet(e.target.checked)}
                      className="mt-0.5 accent-warn"
                    />
                    <span>
                      I confirm this is a <strong>trade-only API Agent key</strong> and understand Mainnet places real
                      orders using real USDC.
                    </span>
                  </label>
                )}

                <div className="flex items-center gap-2">
                  <Button type="submit" size="sm" variant="primary" icon="shield" loading={saving}>
                    Save encrypted {network} wallet
                  </Button>
                </div>
              </form>
            )}
          </div>
        )}
      </div>
    </Card>
  );
}
