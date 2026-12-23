"use client";
/**
 * The one place that knows who is signed in.
 *
 * Sign-in is optional, so every state here has to be a *calm* state: no token means anonymous, a
 * stale token means anonymous once `/auth/me` says 401, and an unreachable backend means anonymous
 * without an error anywhere near the user's face. Only `GET /auth/me` can evict a token.
 *
 * `authRevision` is the signal pages subscribe to. Strategy lists are scoped per user on the
 * server, so signing in, signing out or claiming legacy strategies invalidates everything already
 * on screen — bumping the revision (and wiping the strategy cache) makes those pages refetch under
 * the new scope instead of showing the previous user's rows from memory.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { AuthModal } from "@/components/auth/AuthModal";
import { ApiError, AUTH_TOKEN_STORAGE_KEY, authApi, getAuthToken, setAuthToken } from "./api";
import type { AuthConfig, ProfileUpdatePayload, UserProfile } from "./auth-types";
import { clearStrategyCache } from "./store";
import { requestWalletAddress, signPersonalMessage, type DetectedWallet } from "./wallet";

interface AuthContextValue {
  /** `null` while the stored session is still being resolved, then the profile or `null`. */
  user: UserProfile | null;
  config: AuthConfig | null;
  /** True until the stored token has been resolved, so the navbar can hold a quiet placeholder. */
  loading: boolean;
  /** Increments on every change of *who* is signed in. Put it in a data-loading dependency array. */
  authRevision: number;
  modalOpen: boolean;
  openAuthModal: () => void;
  closeAuthModal: () => void;
  signInWithWallet: (wallet: DetectedWallet) => Promise<void>;
  signInWithGoogle: (credential: string) => Promise<void>;
  linkWallet: (wallet: DetectedWallet) => Promise<void>;
  linkGoogle: (credential: string) => Promise<void>;
  unlinkIdentity: (identityId: string) => Promise<void>;
  updateProfile: (patch: ProfileUpdatePayload) => Promise<void>;
  claimLegacyStrategies: () => Promise<number>;
  refreshUser: () => Promise<void>;
  logout: () => Promise<void>;
  logoutAll: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) throw new Error("useAuth must be used inside <AuthProvider>");
  return context;
}

/** The SIWE round trip both sign-in and linking share: prove the wallet, return what to POST. */
async function proveWallet(wallet: DetectedWallet) {
  const address = await requestWalletAddress(wallet.provider);
  const origin = typeof window === "undefined" ? undefined : window.location.origin;
  const challenge = await authApi.walletNonce(address, origin);
  const signature = await signPersonalMessage(wallet.provider, address, challenge.message);
  return { address, signature, nonce: challenge.nonce, wallet_label: wallet.label };
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<UserProfile | null>(null);
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [loading, setLoading] = useState(true);
  const [modalOpen, setModalOpen] = useState(false);
  const [authRevision, setAuthRevision] = useState(0);

  // Resolve the stored session once. Both requests are fired together so a signed-in reload costs
  // one round trip, not two.
  useEffect(() => {
    const controller = new AbortController();
    let live = true;

    const boot = async () => {
      const token = getAuthToken();
      const [resolvedConfig, profile] = await Promise.all([
        authApi.config(controller.signal).catch(() => null),
        token
          ? authApi.me(controller.signal).catch((err: unknown) => {
              // A token the server no longer honours is simply gone; anything else (offline,
              // 502, a cold VPS) leaves it alone so a reload can still succeed.
              if (err instanceof ApiError && err.status === 401) setAuthToken(null);
              return null;
            })
          : Promise.resolve(null),
      ]);
      if (!live) return;
      if (resolvedConfig) setConfig(resolvedConfig);
      if (profile) setUser(profile);
      setLoading(false);
    };

    void boot();
    return () => {
      live = false;
      controller.abort();
    };
  }, []);

  /** Adopt a freshly minted session (wallet or Google) and tell the rest of the app about it. */
  const adoptSession = useCallback((token: string, profile: UserProfile) => {
    setAuthToken(token);
    clearStrategyCache();
    setUser(profile);
    setModalOpen(false);
    setAuthRevision((r) => r + 1);
  }, []);

  const forgetSession = useCallback(() => {
    setAuthToken(null);
    clearStrategyCache();
    setUser(null);
    setAuthRevision((r) => r + 1);
  }, []);

  // Signing in or out in another tab changes this tab's scope too.
  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      // key === null means "storage was cleared", which counts as a sign-out here.
      if (event.key !== null && event.key !== AUTH_TOKEN_STORAGE_KEY) return;
      const token = getAuthToken();
      if (!token) {
        clearStrategyCache();
        setUser(null);
        setAuthRevision((r) => r + 1);
        return;
      }
      authApi.me().then(
        (profile) => {
          clearStrategyCache();
          setUser(profile);
          setAuthRevision((r) => r + 1);
        },
        () => {
          /* the other tab's token is not usable here; leave this tab as it is */
        },
      );
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  const signInWithWallet = useCallback(
    async (wallet: DetectedWallet) => {
      const session = await authApi.walletVerify(await proveWallet(wallet));
      adoptSession(session.token, session.user);
    },
    [adoptSession],
  );

  const signInWithGoogle = useCallback(
    async (credential: string) => {
      const session = await authApi.googleSignIn(credential);
      adoptSession(session.token, session.user);
    },
    [adoptSession],
  );

  const linkWallet = useCallback(async (wallet: DetectedWallet) => {
    setUser(await authApi.linkWallet(await proveWallet(wallet)));
  }, []);

  const linkGoogle = useCallback(async (credential: string) => {
    setUser(await authApi.linkGoogle(credential));
  }, []);

  const unlinkIdentity = useCallback(async (identityId: string) => {
    // Unlinking can revoke admin status (the allowlist matches on verified identities), so the
    // profile the server returns is authoritative — never patch the old one locally.
    setUser(await authApi.unlinkIdentity(identityId));
  }, []);

  const updateProfile = useCallback(async (patch: ProfileUpdatePayload) => {
    setUser(await authApi.updateProfile(patch));
  }, []);

  const refreshUser = useCallback(async () => {
    if (!getAuthToken()) return;
    try {
      setUser(await authApi.me());
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) forgetSession();
      else throw err;
    }
  }, [forgetSession]);

  const claimLegacyStrategies = useCallback(async () => {
    const { claimed } = await authApi.claimLegacy();
    clearStrategyCache();
    setAuthRevision((r) => r + 1);
    await refreshUser();
    return claimed;
  }, [refreshUser]);

  /** Revoking the session server-side is best effort: this device signs out either way. */
  const logout = useCallback(async () => {
    try {
      await authApi.logout();
    } catch {
      // already expired, revoked, or the server is unreachable
    }
    forgetSession();
  }, [forgetSession]);

  const logoutAll = useCallback(async () => {
    try {
      await authApi.logoutAll();
    } catch {
      // as above
    }
    forgetSession();
  }, [forgetSession]);

  const openAuthModal = useCallback(() => setModalOpen(true), []);
  const closeAuthModal = useCallback(() => setModalOpen(false), []);

  const value = useMemo<AuthContextValue>(
    () => ({
      user,
      config,
      loading,
      authRevision,
      modalOpen,
      openAuthModal,
      closeAuthModal,
      signInWithWallet,
      signInWithGoogle,
      linkWallet,
      linkGoogle,
      unlinkIdentity,
      updateProfile,
      claimLegacyStrategies,
      refreshUser,
      logout,
      logoutAll,
    }),
    [
      user,
      config,
      loading,
      authRevision,
      modalOpen,
      openAuthModal,
      closeAuthModal,
      signInWithWallet,
      signInWithGoogle,
      linkWallet,
      linkGoogle,
      unlinkIdentity,
      updateProfile,
      claimLegacyStrategies,
      refreshUser,
      logout,
      logoutAll,
    ],
  );

  return (
    <AuthContext.Provider value={value}>
      {children}
      <AuthModal />
    </AuthContext.Provider>
  );
}
