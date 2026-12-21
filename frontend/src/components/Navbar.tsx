"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { cn } from "@/lib/format";
import { Icon, LogoMark } from "./ui/icons";

export default function Navbar() {
  const pathname = usePathname();
  const links = [
    { href: "/", label: "Strategies", active: pathname === "/" || /^\/strategy\/[^/]+\/(results|edit)/.test(pathname) },
    { href: "/strategy/new", label: "New strategy", active: pathname.startsWith("/strategy/new"), icon: "plus" as const },
    { href: "/bots", label: "Bots", active: pathname.startsWith("/bots"), icon: "bot" as const },
  ];

  return (
    <header className="sticky top-0 z-40 border-b border-line/80 bg-canvas/75 backdrop-blur-md">
      <div className="mx-auto flex h-14 max-w-[1680px] items-center gap-4 px-4 sm:gap-6 sm:px-6">
        <Link href="/" className="flex items-center gap-2.5 rounded-lg focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-brand">
          <LogoMark />
          <span className="hidden text-[15px] font-semibold tracking-tight min-[400px]:inline">BTC Backtester</span>
        </Link>
        <nav aria-label="Main" className="flex items-center gap-1 text-sm">
          {links.map((link) => (
            <Link
              key={link.href}
              href={link.href}
              aria-current={link.active ? "page" : undefined}
              className={cn(
                "inline-flex h-8 items-center gap-1.5 rounded-lg px-3 font-medium transition-colors focus-visible:outline-2 focus-visible:outline-brand",
                link.active ? "bg-raised text-fg" : "text-muted hover:text-fg",
              )}
            >
              {link.icon && <Icon name={link.icon} size={14} />}
              {link.label}
            </Link>
          ))}
        </nav>
        <p className="ml-auto hidden items-center gap-2 text-xs text-faint md:flex">
          <span className="h-1.5 w-1.5 rounded-full bg-up" />
          BTC/USDT · Binance spot data
        </p>
      </div>
    </header>
  );
}
