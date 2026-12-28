import type { Metadata, Viewport } from "next";
import { IBM_Plex_Mono, IBM_Plex_Sans } from "next/font/google";
import Navbar from "@/components/Navbar";
import { AuthProvider } from "@/lib/auth";
import "./globals.css";

// Exposed under their own names and mapped to --font-sans / --font-mono in globals.css, so the
// Tailwind theme variables never reference themselves.
const plexSans = IBM_Plex_Sans({
  variable: "--font-ibm-plex-sans",
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
  display: "swap",
});
const plexMono = IBM_Plex_Mono({
  variable: "--font-ibm-plex-mono",
  subsets: ["latin"],
  weight: ["400", "500", "600"],
  display: "swap",
});

export const metadata: Metadata = {
  title: { default: "HyperBacktest", template: "%s · HyperBacktest" },
  description:
    "Build rule-based crypto strategies across BTC, ETH, SOL, DOGE, HYPE, and XMR, backtest on multi-year history, and run live Hyperliquid bots.",
};

export const viewport: Viewport = {
  themeColor: "#0b0d10",
  colorScheme: "dark",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" className={`${plexSans.variable} ${plexMono.variable}`}>
      <body className="antialiased">
        {/* One session for the whole app: the navbar, every page and the sign-in dialog share it. */}
        <AuthProvider>
          <Navbar />
          <main className="mx-auto w-full max-w-[1680px] px-4 pb-16 pt-6 sm:px-6 sm:pt-8">{children}</main>
        </AuthProvider>
      </body>
    </html>
  );
}
