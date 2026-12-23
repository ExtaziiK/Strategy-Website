"use client";
/**
 * Google Identity Services, loaded only if the server actually published a client id.
 *
 * GIS renders its own button into a container element and hands back an ID token (`credential`)
 * which the backend verifies against Google's JWKS — nothing is trusted here. When no client id is
 * configured the component still renders, disabled, with a one-line note on how to turn it on, so
 * the sign-in modal never has a silent hole where a button should be.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { cn } from "@/lib/format";
import { Spinner } from "@/components/ui/misc";

const GIS_SRC = "https://accounts.google.com/gsi/client";

interface GoogleCredentialResponse {
  credential?: string;
}

interface GoogleIdApi {
  initialize(options: {
    client_id: string;
    callback: (response: GoogleCredentialResponse) => void;
    auto_select?: boolean;
    cancel_on_tap_outside?: boolean;
    use_fedcm_for_prompt?: boolean;
  }): void;
  renderButton(
    parent: HTMLElement,
    options: {
      type?: "standard" | "icon";
      theme?: "outline" | "filled_blue" | "filled_black";
      size?: "small" | "medium" | "large";
      text?: "signin_with" | "signup_with" | "continue_with" | "signin";
      shape?: "rectangular" | "pill" | "circle" | "square";
      logo_alignment?: "left" | "center";
      width?: number;
    },
  ): void;
  disableAutoSelect(): void;
}

declare global {
  interface Window {
    google?: { accounts?: { id?: GoogleIdApi } };
  }
}

/** One shared load across every mount, so two buttons never inject the script twice. */
let scriptPromise: Promise<GoogleIdApi> | null = null;

function loadGis(): Promise<GoogleIdApi> {
  if (scriptPromise) return scriptPromise;
  scriptPromise = new Promise<GoogleIdApi>((resolve, reject) => {
    if (typeof window === "undefined") {
      reject(new Error("Google Sign-In needs a browser"));
      return;
    }
    const ready = () => {
      const api = window.google?.accounts?.id;
      if (api) resolve(api);
      else reject(new Error("Google Sign-In failed to initialise"));
    };
    const existing = document.querySelector<HTMLScriptElement>(`script[src="${GIS_SRC}"]`);
    if (existing) {
      if (window.google?.accounts?.id) ready();
      else {
        existing.addEventListener("load", ready, { once: true });
        existing.addEventListener("error", () => reject(new Error("Could not reach Google")), { once: true });
      }
      return;
    }
    const script = document.createElement("script");
    script.src = GIS_SRC;
    script.async = true;
    script.defer = true;
    script.addEventListener("load", ready, { once: true });
    script.addEventListener("error", () => reject(new Error("Could not reach Google")), { once: true });
    document.head.appendChild(script);
  }).catch((err) => {
    scriptPromise = null; // let a later mount retry a failed load
    throw err;
  });
  return scriptPromise;
}

/** Google's multicolour "G", used for the placeholder button GIS has not replaced. */
function GoogleMark({ size = 17 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 48 48" aria-hidden="true" focusable="false">
      <path
        fill="#4285F4"
        d="M45.12 24.5c0-1.56-.14-3.06-.4-4.5H24v8.51h11.84c-.51 2.75-2.06 5.08-4.39 6.64v5.52h7.11c4.16-3.83 6.56-9.47 6.56-16.17z"
      />
      <path
        fill="#34A853"
        d="M24 46c5.94 0 10.92-1.97 14.56-5.33l-7.11-5.52c-1.97 1.32-4.49 2.1-7.45 2.1-5.73 0-10.58-3.87-12.31-9.07H4.34v5.7C7.96 41.07 15.4 46 24 46z"
      />
      <path
        fill="#FBBC05"
        d="M11.69 28.18A13.2 13.2 0 0 1 11 24c0-1.45.25-2.86.69-4.18v-5.7H4.34A21.99 21.99 0 0 0 2 24c0 3.55.85 6.91 2.34 9.88l7.35-5.7z"
      />
      <path
        fill="#EA4335"
        d="M24 10.75c3.23 0 6.13 1.11 8.41 3.29l6.31-6.31C34.91 4.18 29.93 2 24 2 15.4 2 7.96 6.93 4.34 14.12l7.35 5.7c1.73-5.2 6.58-9.07 12.31-9.07z"
      />
    </svg>
  );
}

export function GoogleSignInButton({
  clientId,
  enabled,
  onCredential,
  disabled = false,
  mode = "signin",
}: {
  clientId: string | null;
  enabled: boolean;
  onCredential: (credential: string) => Promise<void> | void;
  disabled?: boolean;
  mode?: "signin" | "link";
}) {
  const host = useRef<HTMLDivElement | null>(null);
  const handler = useRef(onCredential);
  const [failed, setFailed] = useState(false);
  const label = mode === "link" ? "Link Google Account" : "Continue with Google";

  // Kept in a ref so re-rendering the parent never re-initialises GIS mid-click.
  useEffect(() => {
    handler.current = onCredential;
  }, [onCredential]);

  const onCredentialResponse = useCallback((response: GoogleCredentialResponse) => {
    const credential = response?.credential;
    if (!credential) return;
    void Promise.resolve(handler.current(credential));
  }, []);

  useEffect(() => {
    if (!enabled || !clientId) return;
    let live = true;
    loadGis().then(
      (api) => {
        if (!live || !host.current) return;
        api.initialize({
          client_id: clientId,
          callback: onCredentialResponse,
          auto_select: false,
          cancel_on_tap_outside: true,
        });
        host.current.replaceChildren();
        api.renderButton(host.current, {
          type: "standard",
          theme: "filled_black",
          size: "large",
          shape: "rectangular",
          text: mode === "link" ? "continue_with" : "signin_with",
          logo_alignment: "left",
          width: Math.min(Math.max(host.current.clientWidth || 320, 200), 400),
        });
      },
      () => {
        if (live) setFailed(true);
      },
    );
    return () => {
      live = false;
    };
  }, [clientId, enabled, mode, onCredentialResponse]);

  if (!enabled || !clientId) {
    return (
      <div className="space-y-1.5">
        <button
          type="button"
          disabled
          title="Google Sign-In is not configured on this server"
          className="inline-flex h-10 w-full cursor-not-allowed items-center justify-center gap-2.5 rounded-lg border border-line bg-raised/60 px-4 text-sm font-medium text-muted opacity-60"
        >
          <GoogleMark />
          {label}
        </button>
        <p className="text-center font-mono text-[10px] leading-4 text-faint">
          Set GOOGLE_CLIENT_ID in server env to activate Google Sign-In
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-1.5">
      <div
        ref={host}
        className={cn(
          "flex min-h-10 items-center justify-center [color-scheme:dark]",
          disabled && "pointer-events-none opacity-50",
        )}
      >
        {/* Replaced by the official GIS button as soon as the script resolves. */}
        <span className="inline-flex items-center gap-2 text-xs text-faint">
          <Spinner size={13} /> Loading Google…
        </span>
      </div>
      {failed && (
        <p className="text-center font-mono text-[10px] leading-4 text-warn">
          Google Sign-In could not load. Check your connection or use a wallet instead.
        </p>
      )}
    </div>
  );
}
