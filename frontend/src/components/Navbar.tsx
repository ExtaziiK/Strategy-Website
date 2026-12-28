"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { UserMenu } from "@/components/auth/UserMenu";
import { cn } from "@/lib/format";
import { LiveTickerRibbon } from "./LiveTickerRibbon";
import { Icon, LogoMark } from "./ui/icons";

/** Results and edit pages belong to "Strategies": `/strategy/results?id=…` plus legacy `/strategy/<id>/results`. */
const STRATEGY_PAGE = /^\/strategy\/(?:[^/]+\/)?(?:results|edit)(?:\/|$)/;

export default function Navbar() {
  const pathname = usePathname();
  const links = [
    { href: "/", label: "Strategies", active: pathname === "/" || STRATEGY_PAGE.test(pathname) },
    // The longest label collapses to its icon on narrow phones so the user menu always fits.
    {
      href: "/strategy/new",
      label: "New strategy",
      active: pathname.startsWith("/strategy/new"),
      icon: "plus" as const,
      compact: true,
    },
    { href: "/bots", label: "Bots", active: pathname.startsWith("/bots"), icon: "bot" as const },
  ];

  return (
    <header className="sticky top-0 z-40 border-b border-line bg-panel/95 backdrop-blur-sm">
      <div className="mx-auto flex h-13 max-w-[1680px] items-center gap-3 px-4 sm:gap-6 sm:px-6">
        <Link
          href="/"
          className="flex shrink-0 items-center gap-2.5 rounded-md focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-brand"
        >
          <LogoMark size={26} />
          <span className="hidden text-[15px] font-semibold text-fg min-[420px]:inline">HyperBacktest</span>
        </Link>

        <nav aria-label="Main" className="flex h-full min-w-0 items-stretch">
          {links.map((link) => (
            <Link
              key={link.href}
              href={link.href}
              aria-current={link.active ? "page" : undefined}
              title={link.compact ? link.label : undefined}
              className={cn(
                // The active indicator sits on the header's bottom border (-bottom-px).
                "relative inline-flex items-center gap-1.5 rounded-sm px-2.5 text-[13px] font-medium transition-colors focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-brand sm:px-3",
                "after:absolute after:inset-x-2.5 after:-bottom-px after:h-0.5 after:rounded-full after:content-[''] sm:after:inset-x-3",
                link.active ? "text-fg after:bg-brand" : "text-muted after:bg-transparent hover:text-fg",
              )}
            >
              {link.icon && <Icon name={link.icon} size={14} />}
              <span className={cn(link.compact && "hidden sm:inline")}>{link.label}</span>
            </Link>
          ))}
        </nav>

        <div className="ml-auto flex h-full min-w-0 items-center gap-4">
          <LiveTickerRibbon />
          <UserMenu />
        </div>
      </div>
    </header>
  );
}
