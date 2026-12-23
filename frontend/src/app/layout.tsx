import type { Metadata, Viewport } from "next";
import { Geist, Geist_Mono, Instrument_Serif } from "next/font/google";
import Navbar from "@/components/Navbar";
import { AuthProvider } from "@/lib/auth";
import "./globals.css";

const geist = Geist({ variable: "--font-geist-sans", subsets: ["latin"], display: "swap" });
const geistMono = Geist_Mono({ variable: "--font-geist-mono", subsets: ["latin"], display: "swap" });
const instrumentSerif = Instrument_Serif({
  variable: "--font-instrument-serif",
  subsets: ["latin"],
  weight: "400",
  display: "swap",
});

export const metadata: Metadata = {
  title: { default: "HyperBacktest", template: "%s · HyperBacktest" },
  description:
    "Build rule-based crypto strategies across BTC, ETH, SOL, DOGE, HYPE, and XMR, backtest on multi-year history, and run live Hyperliquid bots.",
};

export const viewport: Viewport = {
  themeColor: "#040a08",
  colorScheme: "dark",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" className={`${geist.variable} ${geistMono.variable} ${instrumentSerif.variable}`}>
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
