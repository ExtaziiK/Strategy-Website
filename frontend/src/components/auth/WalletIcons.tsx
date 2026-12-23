/**
 * Wallet marks, drawn rather than fetched.
 *
 * EIP-6963 hands over a base64 icon per wallet, but the two this app names explicitly deserve a
 * crisp vector that is always there — including before discovery finishes and when the extension
 * is not installed at all (the "Install" state still has to show you *what* you are installing).
 * These are deliberately simplified geometric takes sized for 20–28px chrome.
 */

/** Rabby's periwinkle silhouette, reduced to one rounded body and an eye. */
export function RabbyMark({ size = 22 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <defs>
        <linearGradient id="wallet-mark-rabby" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stopColor="#8e9dff" />
          <stop offset="100%" stopColor="#5f72ff" />
        </linearGradient>
      </defs>
      <path
        fill="url(#wallet-mark-rabby)"
        d="M3.1 13.7c0-4.1 3.5-7.4 7.9-7.4 3.2 0 6 1.7 7.2 4.2.5 1 1.4 1.2 2.1.9.7-.3 1.4.4 1 1.1-.7 1.3-2.2 2-3.7 1.7l-1.9-.4c-.8-.2-1.3.8-.6 1.4l1.5 1.3c1.1 1 .4 2.8-1.1 2.8h-7c-2.9 0-5.4-2.4-5.4-5.6Z"
      />
      <circle cx="8.9" cy="11.9" r="1.15" fill="#f4f6ff" />
    </svg>
  );
}

/** MetaMask's fox, flattened into ears, a head, a mask band and a muzzle. */
export function MetaMaskMark({ size = 22 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <path fill="#e2761b" d="M2.3 2.2 10 7.3 8.2 3.2Z" />
      <path fill="#e2761b" d="M21.7 2.2 14 7.3l1.8-4.1Z" />
      <path
        fill="#e4761b"
        d="M8.2 3.2 10 7.3h4l1.8-4.1 5.9-1-1.6 10.3-2 5.5L12 21.8l-6.1-3.8-2-5.5L2.3 2.2Z"
      />
      <path fill="#f6851b" d="M8.1 10.7h7.8l-.7 3.6H8.8Z" />
      <path fill="#2a1f18" d="M8.9 11.5h1.9l-.3 2H9.2Zm4.3 0h1.9l.2 2h-1.8Z" />
      <path fill="#f6f1ec" d="M9.3 16.3h5.4L12 19.9Z" />
    </svg>
  );
}

/** Anything else EIP-6963 announced: a neutral chip so the row still has a mark. */
export function WalletGlyph({ size = 22 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d="M3.5 8A2.5 2.5 0 0 1 6 5.5h11V8M3.5 8v9.5A2 2 0 0 0 5.5 19.5h13a2 2 0 0 0 2-2V15M3.5 8h16a2 2 0 0 1 2 2v1.5M20.5 11.5h-3.2a1.75 1.75 0 0 0 0 3.5h3.2" />
    </svg>
  );
}
