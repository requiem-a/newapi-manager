import { CalendarCheck, ChartLine, ChevronDown, Globe, KeyRound, LayoutDashboard, LogOut, Menu, Moon, Settings, Sun } from "lucide-react";
import { useTheme } from "next-themes";
import { useState, type ReactNode } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";

function ThemeToggleButton({ theme, setTheme }: { theme: string | undefined; setTheme: (t: string) => void }) {
  const isDark = theme === "dark" || (theme === "system" && typeof window !== "undefined" && window.matchMedia("(prefers-color-scheme: dark)").matches);
  return (
    <Button
      variant="ghost"
      size="icon"
      className="size-8 rounded-full text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
      onClick={() => setTheme(isDark ? "light" : "dark")}
      aria-label={isDark ? "切换到浅色主题" : "切换到深色主题"}
      title={isDark ? "切换到浅色" : "切换到深色"}
    >
      {isDark ? <Sun className="size-4" strokeWidth={1.8} /> : <Moon className="size-4" strokeWidth={1.8} />}
    </Button>
  );
}

import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
import { useAuth } from "@/shared/auth/use-auth";
import { cn } from "@/shared/lib/cn";

const navigation = [
  { href: "/sites", label: "站点与账号", icon: Globe },
  { href: "/checkin", label: "签到", icon: CalendarCheck },
  { href: "/pricing", label: "价格监控", icon: ChartLine },
  { href: "/keys", label: "密钥", icon: KeyRound },
  { href: "/dashboard", label: "总览", icon: LayoutDashboard },
  { href: "/settings", label: "设置", icon: Settings },
] as const;

export function AppShell() {
  const { logout } = useAuth();
  const { theme, setTheme } = useTheme();
  const [mobileOpen, setMobileOpen] = useState(false);
  const location = useLocation();
  const [keysExpanded, setKeysExpanded] = useState(() => location.pathname === "/keys");
  const keyScope = new URLSearchParams(location.search).get("scope");

  function closeMobile() {
    setMobileOpen(false);
  }

  function navigationLinks(): ReactNode {
    return navigation.map(({ href, label, icon: Icon }) => {
      if (href === "/keys") {
        const keysActive = location.pathname === "/keys";
        return (
          <div key={href} className="space-y-1">
            <button
              type="button"
              className={cn(
                "group flex h-10 w-full items-center gap-3 rounded-md px-3 text-left text-[15px] font-normal text-muted-foreground transition-colors hover:bg-secondary/55 hover:text-foreground",
                keysActive && "bg-secondary/60 text-foreground",
              )}
              aria-expanded={keysExpanded}
              onClick={() => setKeysExpanded((expanded) => !expanded)}
            >
              <span className="flex size-6 shrink-0 items-center justify-center">
                <Icon className={cn("size-[18px] text-muted-foreground", keysActive && "text-foreground")} strokeWidth={1.8} />
              </span>
              <span className="flex-1">{label}</span>
              <ChevronDown className={cn("size-3.5 transition-transform", !keysExpanded && "-rotate-90")} aria-hidden="true" />
            </button>
            {keysExpanded ? (
              <div className="ml-9 space-y-0.5 border-l border-sidebar-border/70 pl-2">
                {(["public", "paid"] as const).map((tier) => (
                  <Link
                    key={tier}
                    to={`/keys?scope=${tier}`}
                    onClick={closeMobile}
                    aria-current={keysActive && keyScope === tier ? "page" : undefined}
                    className={cn(
                      "flex h-8 items-center rounded-md px-2.5 text-sm text-muted-foreground transition-colors hover:bg-secondary/55 hover:text-foreground",
                      keysActive && keyScope === tier && "bg-secondary/60 text-foreground",
                    )}
                  >
                    {tier === "public" ? "公益" : "付费"}
                  </Link>
                ))}
              </div>
            ) : null}
          </div>
        );
      }
      const link = (
        <NavLink
          key={href}
          to={href}
          onClick={closeMobile}
          className={({ isActive }) => cn(
            "group flex h-10 items-center gap-3 rounded-md px-3 text-[15px] font-normal text-muted-foreground transition-colors hover:bg-secondary/55 hover:text-foreground",
            isActive && "bg-secondary/60 text-foreground",
          )}
        >
          {({ isActive }) => (
            <>
              <span className="flex size-6 shrink-0 items-center justify-center">
                <Icon className={cn("size-[18px] text-muted-foreground", isActive && "text-foreground")} strokeWidth={1.8} />
              </span>
              {label}
            </>
          )}
        </NavLink>
      );
      if (href !== "/dashboard") return link;
      return <div key={href} className="space-y-1">
        {link}
        <div className="ml-9 border-l border-sidebar-border/70 pl-2">
          <NavLink to="/usage" onClick={closeMobile} className={({ isActive }) => cn(
            "flex h-8 items-center rounded-md px-2.5 text-sm text-muted-foreground transition-colors hover:bg-secondary/55 hover:text-foreground",
            isActive && "bg-secondary/60 text-foreground",
          )}>用量</NavLink>
        </div>
      </div>;
    });
  }

  const navigationContent = (
    <nav className="mt-8 min-h-0 flex-1 overflow-y-auto overscroll-contain pr-2 pb-2" aria-label="主导航">
      <div className="space-y-1">{navigationLinks()}</div>
    </nav>
  );

  const footerControl = (
    <div className="flex h-9 items-center justify-between gap-1 px-2.5">
      <Button
        variant="ghost"
        size="sm"
        className="h-8 gap-1.5 px-2.5 text-xs font-normal text-muted-foreground hover:text-foreground"
        onClick={() => void logout()}
      >
        <LogOut className="size-4" strokeWidth={1.8} />
        退出登录
      </Button>
    </div>
  );

  return (
    <div className="min-h-screen bg-background">
      <aside className="fixed inset-y-0 left-0 z-30 hidden h-screen w-[280px] flex-col overflow-hidden bg-sidebar px-4 py-5 lg:flex">
        <div className="flex h-7 shrink-0 items-center px-2.5">
          <Link to="/sites" className="truncate text-xl font-semibold text-foreground">
            API Manager
          </Link>
        </div>
        {navigationContent}
        <div className="relative z-10 mt-4 shrink-0 border-t border-sidebar-border/60 bg-sidebar pt-4">{footerControl}</div>
      </aside>

      <div className="flex min-h-screen flex-col lg:pl-[280px]">
        {/* 桌面顶栏：右侧圆形主题切换 + 登出 */}
        <header className="sticky top-0 z-40 hidden h-12 items-center justify-end gap-1.5 border-b bg-background/80 px-5 backdrop-blur-sm lg:flex">
          <ThemeToggleButton theme={theme} setTheme={setTheme} />
          <Button
            variant="ghost"
            size="sm"
            className="h-8 gap-1.5 px-2.5 text-xs font-normal text-muted-foreground hover:text-foreground"
            onClick={() => void logout()}
          >
            <LogOut className="size-4" strokeWidth={1.8} />
            退出登录
          </Button>
        </header>

        <header className="sticky top-0 z-40 flex h-12 items-center gap-3 border-b bg-background px-4 lg:hidden">
          <Sheet open={mobileOpen} onOpenChange={setMobileOpen}>
            <SheetTrigger asChild>
              <Button variant="ghost" size="icon" className="size-8 shrink-0" aria-label="打开导航">
                <Menu className="size-4" />
              </Button>
            </SheetTrigger>
            <SheetContent side="left" className="flex h-dvh max-h-dvh w-72 flex-col gap-0 overflow-hidden bg-sidebar px-3 py-4 [&>button]:right-2 [&>button]:top-3.5 [&>button]:flex [&>button]:size-7 [&>button]:items-center [&>button]:justify-center">
              <SheetHeader className="h-7 shrink-0 px-2.5 text-left">
                <SheetTitle className="flex h-7 items-center text-lg">API Manager</SheetTitle>
                <SheetDescription className="sr-only">主导航</SheetDescription>
              </SheetHeader>
              <nav className="mt-5 min-h-0 flex-1 overflow-y-auto overscroll-contain pr-1 pb-2" aria-label="主导航">
                <div className="space-y-1">{navigationLinks()}</div>
              </nav>
              <div className="relative z-10 mt-3 shrink-0 border-t border-sidebar-border/60 bg-sidebar pt-3">{footerControl}</div>
            </SheetContent>
          </Sheet>
          <span className="truncate text-sm font-semibold text-foreground">API Manager</span>
          <div className="ml-auto flex items-center gap-1">
            <ThemeToggleButton theme={theme} setTheme={setTheme} />
          </div>
        </header>

        <main className="w-full flex-1 px-4 py-5 sm:px-6 lg:py-6">
          <Outlet />
        </main>
        <footer className="border-t px-4 py-3 sm:px-6">
          <p className="text-[11px] text-muted-foreground">
            API Manager · 数据仅存于本地
          </p>
        </footer>
      </div>
    </div>
  );
}
