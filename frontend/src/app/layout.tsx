import type { Metadata, Viewport } from "next";
import { Geist } from "next/font/google";
import Navbar from "@/components/Navbar";
import "./globals.css";

const geist = Geist({ variable: "--font-geist-sans", subsets: ["latin"], display: "swap" });

export const metadata: Metadata = {
  title: { default: "BTC Backtester", template: "%s · BTC Backtester" },
  description: "Build rule-based Bitcoin trading strategies and backtest them on years of Binance BTC/USDT data.",
};

export const viewport: Viewport = {
  themeColor: "#0a0d12",
  colorScheme: "dark",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" className={geist.variable}>
      <body className="antialiased">
        <Navbar />
        <main className="mx-auto w-full max-w-[1680px] px-4 pb-16 pt-6 sm:px-6 sm:pt-8">{children}</main>
      </body>
    </html>
  );
}
