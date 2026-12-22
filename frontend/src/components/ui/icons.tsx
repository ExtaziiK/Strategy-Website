import type { SVGProps } from "react";

const PATHS = {
  plus: "M12 5v14M5 12h14",
  play: "M7 4.5v15l12.5-7.5z",
  save: "M5 3h11l3 3v15H5zM8 3v5h7M8 21v-7h8v7",
  trash: "M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3",
  copy: "M9 9h11v11H9zM5 15V4h11",
  edit: "M4 20h4L19 9l-4-4L4 16zM13.5 6.5l4 4",
  x: "M6 6l12 12M18 6L6 18",
  chevronDown: "M6 9l6 6 6-6",
  chevronRight: "M9 6l6 6-6 6",
  arrowLeft: "M19 12H5M11 18l-6-6 6-6",
  arrowRight: "M5 12h14M13 6l6 6-6 6",
  maximize: "M8 3H3v5M21 8V3h-5M3 16v5h5M16 21h5v-5",
  minimize: "M3 8h5V3M16 3v5h5M21 16h-5v5M8 21v-5H3",
  download: "M12 3v12M7 10l5 5 5-5M5 21h14",
  alert: "M12 3.5L22 20H2zM12 10v4.5M12 17.5v.01",
  refresh: "M20 11a8 8 0 1 0-2.34 5.66M20 4v7h-7",
  panel: "M3 4h18v16H3zM15 4v16",
  compare: "M12 3v18M3 5h18v14H3z",
  fit: "M3 12h18M7 8l-4 4 4 4M17 8l4 4-4 4",
  check: "M5 12.5l4.5 4.5L19 7",
  chart: "M8 3v18M6 7h4v9H6zM16 3v18M14 6h4v6h-4z",
  sparkle: "M12 3l1.9 5.6L19.5 10l-5.6 1.9L12 17.5l-1.9-5.6L4.5 10l5.6-1.4z",
  clock: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7v5l3 2",
  info: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 11v5M12 8v.01",
  bot: "M12 3v3M7 9h10a3 3 0 0 1 3 3v5a3 3 0 0 1-3 3H7a3 3 0 0 1-3-3v-5a3 3 0 0 1 3-3zM9.5 14h.01M14.5 14h.01M9.5 17.5h5",
  bolt: "M13 2L4 14h7l-1 8 10-12h-7l0-8z",
  shield: "M12 3l7 3v6c0 4.5-3 7.8-7 9-4-1.2-7-4.5-7-9V6l7-3z",
  stop: "M6 6h12v12H6z",
  lock: "M7 11V7a5 5 0 0 1 10 0v4M5 11h14v9H5z",
  power: "M12 3v9M7.2 6.8a7 7 0 1 0 9.6 0",
} as const;

export type IconName = keyof typeof PATHS;

interface IconProps extends SVGProps<SVGSVGElement> {
  name: IconName;
  size?: number;
}

export function Icon({ name, size = 16, strokeWidth = 1.9, ...props }: IconProps) {
  const filled = name === "play";
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill={filled ? "currentColor" : "none"}
      stroke="currentColor"
      strokeWidth={filled ? 1 : strokeWidth}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      {...props}
    >
      <path d={PATHS[name]} />
    </svg>
  );
}

export function LogoMark({ size = 28 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden="true" focusable="false">
      <defs>
        <linearGradient id="logo-hl-bg" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stopColor="#0d2922" />
          <stop offset="100%" stopColor="#05130f" />
        </linearGradient>
        <linearGradient id="logo-hl-mint" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stopColor="#b8ffef" />
          <stop offset="100%" stopColor="#2dd4a8" />
        </linearGradient>
      </defs>
      <rect width="31" height="31" x="0.5" y="0.5" rx="8" fill="url(#logo-hl-bg)" stroke="#264037" />
      <path d="M10.5 7v18M21.5 5.5v21" stroke="#97fce4" strokeOpacity=".42" strokeWidth="1.5" strokeLinecap="round" />
      <rect x="7.5" y="11" width="6" height="9.5" rx="1.6" fill="url(#logo-hl-mint)" />
      <rect x="18.5" y="8" width="6" height="8.5" rx="1.6" fill="#97fce4" fillOpacity=".9" />
    </svg>
  );
}
