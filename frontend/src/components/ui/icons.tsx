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
  upload: "M12 16V4M7 9l5-5 5 5M5 21h14",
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
  user: "M12 12a4.2 4.2 0 1 0 0-8.4 4.2 4.2 0 0 0 0 8.4zM4.5 20.5a7.5 7.5 0 0 1 15 0",
  wallet: "M3 7.5A2.5 2.5 0 0 1 5.5 5H17v2.5M3 7.5V18a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-3M3 7.5h16a2 2 0 0 1 2 2V15M21 15h-4a2 2 0 0 1 0-4h4",
  logout: "M15 5V4a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v16a1 1 0 0 0 1 1h9a1 1 0 0 0 1-1v-1M10 12h11M17.5 8.5L21 12l-3.5 3.5",
  link: "M10.5 13.5a4 4 0 0 0 5.66 0l3-3a4 4 0 1 0-5.66-5.66l-1.1 1.1M13.5 10.5a4 4 0 0 0-5.66 0l-3 3a4 4 0 1 0 5.66 5.66l1.1-1.1",
  unlink: "M9.5 14.5l-2 2a4 4 0 1 1-5.66-5.66l2-2M14.5 9.5l2-2a4 4 0 1 0-5.66-5.66l-2 2M3 3l18 18",
  key: "M15.5 3a5.5 5.5 0 1 0-4.1 9.17L4 19.57V22h2.43l1.2-1.2v-1.8h1.8l1.2-1.2v-1.8h1.77l1.03-1.03A5.5 5.5 0 0 0 15.5 3zM16.6 7.4h.01",
  external: "M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5",
  mail: "M3 6.5h18v11H3zM3.5 7l8.5 6 8.5-6",
  layers: "M12 3L3 8l9 5 9-5-9-5zM3 12l9 5 9-5M3 16l9 5 9-5",
  news: "M4 5h12v14H6a2 2 0 0 1-2-2V5zM16 9h4v8a2 2 0 0 1-2 2h-2M8 9h4M8 13h4",
  search: "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM20 20l-4.2-4.2",
  rows: "M3 5h18v14H3zM3 10h18M3 14.5h18",
  grid: "M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z",
  // A die showing three: random re-sequencing (Monte Carlo).
  dice: "M6 3h12a3 3 0 0 1 3 3v12a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3V6a3 3 0 0 1 3-3zM7.25 8a.75.75 0 1 0 1.5 0a.75.75 0 1 0-1.5 0M11.25 12a.75.75 0 1 0 1.5 0a.75.75 0 1 0-1.5 0M15.25 16a.75.75 0 1 0 1.5 0a.75.75 0 1 0-1.5 0",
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
  // Two candles on a slate tile: flat fills, no gradients, so it holds up at favicon size.
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden="true" focusable="false">
      <rect width="31" height="31" x="0.5" y="0.5" rx="7" fill="#171b22" stroke="#313846" />
      <path d="M10.5 7v18M21.5 5.5v21" stroke="#636d7e" strokeWidth="1.5" strokeLinecap="round" />
      <rect x="7.5" y="11" width="6" height="9.5" rx="1.4" fill="#3b82f6" />
      <rect x="18.5" y="8" width="6" height="8.5" rx="1.4" fill="#93c5fd" />
    </svg>
  );
}
