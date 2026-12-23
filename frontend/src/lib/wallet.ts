"use client";
/**
 * Zero-dependency EVM wallet discovery and EIP-191 message signing.
 *
 * Rabby and MetaMask both inject into the same page, and whichever loads last used to win
 * `window.ethereum` outright. EIP-6963 fixed that by having every wallet *announce* itself, so this
 * module listens for those announcements first and only falls back to the legacy `window.ethereum`
 * shapes (the `providers` array, then the single provider) for wallets that stayed quiet.
 *
 * Nothing here ever asks for a private key or sends a transaction: the only wallet operations are
 * `eth_requestAccounts` (which address are you?) and `personal_sign` (prove it) — gasless, and
 * incapable of moving funds.
 */
import { useCallback, useEffect, useMemo, useState } from "react";

/** The slice of EIP-1193 this app uses. */
export interface Eip1193Provider {
  request(args: { method: string; params?: unknown[] }): Promise<unknown>;
  on?(event: string, handler: (...args: unknown[]) => void): void;
  removeListener?(event: string, handler: (...args: unknown[]) => void): void;
  /** Vendor flags, still the only way to tell legacy injected providers apart. */
  isRabby?: boolean;
  isMetaMask?: boolean;
  /** Set by MetaMask's multi-wallet shim and by Coinbase Wallet. */
  providers?: Eip1193Provider[];
}

export interface Eip6963ProviderInfo {
  uuid: string;
  name: string;
  icon: string;
  rdns: string;
}

export interface Eip6963ProviderDetail {
  info: Eip6963ProviderInfo;
  provider: Eip1193Provider;
}

/** One wallet the user could sign in with. `label` is what the backend records. */
export interface DetectedWallet {
  id: string;
  label: "rabby" | "metamask" | string;
  name: string;
  rdns: string | null;
  icon?: string;
  provider: Eip1193Provider;
}

interface Eip6963AnnounceEvent extends CustomEvent<Eip6963ProviderDetail> {
  type: "eip6963:announceProvider";
}

declare global {
  interface Window {
    ethereum?: Eip1193Provider;
  }
  interface WindowEventMap {
    "eip6963:announceProvider": Eip6963AnnounceEvent;
  }
}

const RABBY_RDNS = "io.rabby";
const METAMASK_RDNS = ["io.metamask", "io.metamask.flask"];

export const RABBY_INSTALL_URL = "https://rabby.io/";
export const METAMASK_INSTALL_URL = "https://metamask.io/";

// ── Classification ───────────────────────────────────────────────────────────

export function isRabbyWallet(wallet: DetectedWallet): boolean {
  return (
    wallet.rdns === RABBY_RDNS ||
    wallet.name.toLowerCase().includes("rabby") ||
    wallet.provider.isRabby === true
  );
}

export function isMetaMaskWallet(wallet: DetectedWallet): boolean {
  if (isRabbyWallet(wallet)) return false; // Rabby also sets isMetaMask for compatibility
  return (
    (wallet.rdns !== null && METAMASK_RDNS.includes(wallet.rdns)) ||
    wallet.name.toLowerCase().includes("metamask") ||
    wallet.provider.isMetaMask === true
  );
}

/** The short label stored alongside the identity, so the profile can show the right badge. */
function labelFor(name: string, rdns: string | null, provider: Eip1193Provider): string {
  const probe: DetectedWallet = { id: rdns ?? name, label: "", name, rdns, provider };
  if (isRabbyWallet(probe)) return "rabby";
  if (isMetaMaskWallet(probe)) return "metamask";
  return name.trim().toLowerCase().slice(0, 32) || "wallet";
}

function toWallet(name: string, rdns: string | null, provider: Eip1193Provider, icon?: string): DetectedWallet {
  return { id: rdns ?? name, label: labelFor(name, rdns, provider), name, rdns, icon, provider };
}

// ── Discovery ────────────────────────────────────────────────────────────────

/**
 * Wallets that never announced themselves. Checked in specificity order — Rabby sets `isMetaMask`
 * too, so it has to be identified before the MetaMask test runs.
 */
function legacyWallets(): DetectedWallet[] {
  if (typeof window === "undefined") return [];
  const root = window.ethereum;
  if (!root) return [];
  const candidates = Array.isArray(root.providers) && root.providers.length > 0 ? root.providers : [root];
  const found: DetectedWallet[] = [];
  for (const provider of candidates) {
    if (!provider || typeof provider.request !== "function") continue;
    if (provider.isRabby) found.push(toWallet("Rabby Wallet", RABBY_RDNS, provider));
    else if (provider.isMetaMask) found.push(toWallet("MetaMask", METAMASK_RDNS[0], provider));
    else found.push(toWallet("Injected Wallet", null, provider));
  }
  return found;
}

/**
 * Ask every installed wallet to announce itself and collect the answers.
 *
 * Announcements are synchronous, but a wallet that injects late can answer a frame or two after the
 * request, so callers re-run this (via `refresh()`) when the sign-in modal opens.
 */
function requestAnnouncements(onWallet: (wallet: DetectedWallet) => void): () => void {
  if (typeof window === "undefined") return () => {};
  const handler = (event: Eip6963AnnounceEvent) => {
    const detail = event.detail;
    if (!detail?.provider || typeof detail.provider.request !== "function") return;
    const { name, rdns, icon } = detail.info ?? ({} as Eip6963ProviderInfo);
    onWallet(toWallet(name || "Injected Wallet", rdns || null, detail.provider, icon));
  };
  window.addEventListener("eip6963:announceProvider", handler);
  window.dispatchEvent(new Event("eip6963:requestProvider"));
  return () => window.removeEventListener("eip6963:announceProvider", handler);
}

/** `uuid` is per page load, so `rdns` is the stable identity; names are the last resort. */
function dedupeKey(wallet: DetectedWallet): string {
  return (wallet.rdns ?? wallet.name).toLowerCase();
}

function mergeWallets(existing: DetectedWallet[], incoming: DetectedWallet[]): DetectedWallet[] {
  const byKey = new Map(existing.map((wallet) => [dedupeKey(wallet), wallet]));
  let changed = false;
  for (const wallet of incoming) {
    const key = dedupeKey(wallet);
    if (byKey.has(key)) continue;
    byKey.set(key, wallet);
    changed = true;
  }
  return changed ? [...byKey.values()] : existing;
}

/**
 * Every EVM wallet in this browser, split into the two the UI names explicitly plus the rest.
 *
 * Discovery runs in an effect (never during render) so the first paint is identical on the server
 * and the client — the static export would hydrate-mismatch otherwise.
 */
export function useDetectedWallets() {
  const [wallets, setWallets] = useState<DetectedWallet[]>([]);
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    let live = true;
    const collect = (wallet: DetectedWallet) => {
      if (live) setWallets((prev) => mergeWallets(prev, [wallet]));
    };
    const stop = requestAnnouncements(collect);
    // Anything that did not announce itself is still usable through window.ethereum. Appended
    // after a tick so an announcing wallet always wins the dedupe for its rdns.
    const timer = window.setTimeout(() => {
      if (live) setWallets((prev) => mergeWallets(prev, legacyWallets()));
    }, 120);
    return () => {
      live = false;
      window.clearTimeout(timer);
      stop();
    };
  }, [nonce]);

  const refresh = useCallback(() => setNonce((n) => n + 1), []);

  return useMemo(() => {
    const rabby = wallets.find(isRabbyWallet) ?? null;
    const metamask = wallets.find(isMetaMaskWallet) ?? null;
    const otherWallets = wallets.filter((w) => w !== rabby && w !== metamask);
    return { wallets, rabby, metamask, otherWallets, refresh };
  }, [wallets, refresh]);
}

// ── Signing ──────────────────────────────────────────────────────────────────

interface ProviderError {
  code?: number;
  message?: string;
}

function providerError(err: unknown): ProviderError {
  return typeof err === "object" && err !== null ? (err as ProviderError) : {};
}

/** Wallet rejections and duplicate prompts are expected outcomes, not crashes — say so plainly. */
function friendlyWalletError(err: unknown): Error {
  const { code, message } = providerError(err);
  const text = String(message ?? "").toLowerCase();
  if (code === 4001 || text.includes("user rejected") || text.includes("action_rejected")) {
    return new Error("Signature request was cancelled.");
  }
  if (code === -32002 || text.includes("already pending")) {
    return new Error("Check your wallet extension — a connection prompt is already waiting.");
  }
  if (code === 4100 || text.includes("unauthorized")) {
    return new Error("Your wallet has not authorised this site yet. Unlock it and try again.");
  }
  return new Error(message?.trim() || "Your wallet could not complete this request.");
}

const ADDRESS_RE = /^0x[0-9a-fA-F]{40}$/;

/** Prompt for access and return the primary account. */
export async function requestWalletAddress(provider: Eip1193Provider): Promise<string> {
  let accounts: unknown;
  try {
    accounts = await provider.request({ method: "eth_requestAccounts" });
  } catch (err) {
    throw friendlyWalletError(err);
  }
  const first = Array.isArray(accounts) ? accounts[0] : null;
  if (typeof first !== "string" || !ADDRESS_RE.test(first.trim())) {
    throw new Error("No account was shared. Unlock your wallet and select an address.");
  }
  return first.trim();
}

/** UTF-8 → `0x…` hex, so the wallet renders the EIP-4361 text rather than guessing at an encoding. */
function toHexMessage(message: string): string {
  const bytes = new TextEncoder().encode(message);
  let hex = "0x";
  for (const byte of bytes) hex += byte.toString(16).padStart(2, "0");
  return hex;
}

/**
 * Sign the SIWE challenge with EIP-191 `personal_sign`.
 *
 * The message goes over the wire as hex: a plain string is ambiguous (some wallets parse a
 * `0x`-looking body as bytes), and hex is what makes Rabby, MetaMask and a hardware wallet behind
 * either of them all display the same human-readable challenge.
 */
export async function signPersonalMessage(
  provider: Eip1193Provider,
  address: string,
  message: string,
): Promise<string> {
  let signature: unknown;
  try {
    signature = await provider.request({
      method: "personal_sign",
      params: [toHexMessage(message), address],
    });
  } catch (err) {
    throw friendlyWalletError(err);
  }
  if (typeof signature !== "string" || !signature.startsWith("0x")) {
    throw new Error("Your wallet returned an unreadable signature.");
  }
  return signature;
}

/** `0x1234…abcd` — enough to recognise an address, short enough for a button. */
export function shortenAddress(addr: string): string {
  const value = (addr ?? "").trim();
  return value.length > 12 ? `${value.slice(0, 6)}…${value.slice(-4)}` : value;
}
