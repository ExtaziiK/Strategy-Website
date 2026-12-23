/**
 * Sign-in, profile and linked-identity shapes — the mirror of backend `app/models_auth.py`.
 *
 * Sign-in is optional everywhere: an anonymous visitor keeps the full backtest preview, and a
 * signed-in user additionally gets private strategies, stored builder defaults and (when the server
 * allowlists them) live bot controls. Nothing in here ever carries a secret: no token, nonce or
 * signature is part of a profile.
 */
import type { CoinSymbol } from "./coins";

export type AuthProvider = "google" | "wallet";

/** What this server supports, read once at page load so the right buttons render. */
export interface AuthConfig {
  google_enabled: boolean;
  /** Public by design — a GIS client id ships in every page that uses it. */
  google_client_id: string | null;
  wallet_enabled: boolean;
  storage_backend: string;
}

/** The single-use EIP-4361 challenge the wallet has to sign. */
export interface WalletNonceResponse {
  nonce: string;
  message: string;
  expires_at: string;
}

export interface LinkedIdentity {
  id: string;
  provider: AuthProvider;
  email: string | null;
  wallet_address: string | null;
  wallet_label: string | null;
  created_at: string | null;
}

export interface UserStats {
  saved_strategies: number;
  /** Unowned strategies, claimable with `POST /auth/claim-legacy`. */
  legacy_strategies: number;
}

export interface UserProfile {
  id: string;
  display_name: string;
  email: string | null;
  avatar_url: string | null;
  bio: string;
  default_coin: string;
  default_exchange: string;
  default_timeframe: string;
  /** Derived from AUTH_ADMIN_EMAILS / AUTH_ADMIN_WALLETS on the server, never self-asserted. */
  is_admin: boolean;
  created_at: string | null;
  last_login_at: string | null;
  identities: LinkedIdentity[];
  stats: UserStats;
}

export interface AuthSessionResponse {
  token: string;
  expires_at: string;
  user: UserProfile;
}

/** Partial profile update: only the keys sent are written. `avatar_url: ""` clears it. */
export interface ProfileUpdatePayload {
  display_name?: string;
  bio?: string;
  avatar_url?: string;
  default_coin?: CoinSymbol;
  default_exchange?: string;
  default_timeframe?: string;
}

export interface ClaimLegacyResponse {
  claimed: number;
}
