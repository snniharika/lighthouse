import {
  Activity,
  Bell,
  ChevronLeft,
  ChevronRight,
  Command,
  Gauge,
  LayoutDashboard,
  LogOut,
  Menu,
  Moon,
  Search,
  Sun,
  Waves,
  X,
} from "lucide-react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { useState } from "react";
import { useAuth } from "../contexts/AuthContext";
import { useRealtime } from "../contexts/RealtimeContext";
import { useTheme } from "../contexts/ThemeContext";
import type { ConnectionState } from "../contexts/RealtimeContext";

const navigation = [
  { label: "Overview", path: "/", icon: LayoutDashboard },
  { label: "Events", path: "/events", icon: Activity },
  { label: "Alerts", path: "/alerts", icon: Bell },
  { label: "Search", path: "/search", icon: Search },
  { label: "Observability", path: "/observability", icon: Gauge },
];

const titles: Record<string, string> = {
  "/": "Overview",
  "/events": "Events",
  "/alerts": "Alerts",
  "/search": "Search",
  "/observability": "Observability",
};

export function AppLayout() {
  const { username, signOut } = useAuth();
  const { theme, toggleTheme } = useTheme();
  const { eventState, alertState } = useRealtime();
  const [mobileOpen, setMobileOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const location = useLocation();
  const navigate = useNavigate();
  const title = titles[location.pathname] ?? "Lighthouse";
  const overallState =
    eventState === "live" && alertState === "live"
      ? "live"
      : [eventState, alertState].includes("reconnecting")
        ? "reconnecting"
        : [eventState, alertState].includes("connecting")
          ? "connecting"
          : "offline";

  const logout = () => {
    signOut();
    navigate("/login", { replace: true });
  };

  return (
    <div className="app-shell min-h-screen text-main">
      {mobileOpen && (
        <button
          className="fixed inset-0 z-30 bg-black/35 lg:hidden"
          aria-label="Close navigation"
          onClick={() => setMobileOpen(false)}
        />
      )}
      <aside
        className={`app-sidebar fixed inset-y-0 left-0 z-40 flex w-[264px] flex-col border-r transition-all duration-200 lg:translate-x-0 ${
          collapsed ? "lg:w-[84px]" : ""
        } ${mobileOpen ? "translate-x-0" : "-translate-x-full"}`}
      >
        <div className={`sidebar-brand flex items-center justify-between px-6 ${collapsed ? "lg:justify-center" : ""}`}>
          <NavLink
            to="/"
            className={`flex items-center gap-3 ${collapsed ? "lg:justify-center" : ""}`}
            onClick={() => setMobileOpen(false)}
          >
            <span className="brand-mark"><Waves size={19} strokeWidth={1.8} /></span>
            <span className={`wordmark text-[30px] leading-none ${collapsed ? "lg:hidden" : ""}`}>
              Lighthouse
            </span>
          </NavLink>
          <button
            className="rounded-lg p-2 text-muted hover:bg-subtle lg:hidden"
            aria-label="Close navigation"
            onClick={() => setMobileOpen(false)}
          >
            <X size={19} />
          </button>
        </div>
        <div className="sidebar-divider mx-5 mb-6 mt-1 border-t" />
        <p className={`sidebar-section-label px-6 pb-3 ${collapsed ? "lg:hidden" : ""}`}>Workspace</p>
        <nav className="space-y-1 px-3">
          {navigation.map(({ label, path, icon: Icon }) => (
            <NavLink
              key={path}
              to={path}
              end={path === "/"}
              onClick={() => setMobileOpen(false)}
              className={({ isActive }) =>
                `nav-item sidebar-nav-item ${isActive ? "nav-item-active" : ""} ${collapsed ? "lg:justify-center lg:px-0" : ""}`
              }
              title={collapsed ? label : undefined}
            >
              <Icon size={18} strokeWidth={1.8} />
              <span className={collapsed ? "lg:hidden" : ""}>{label}</span>
              {path === "/alerts" && (
                <span className="ml-auto h-1.5 w-1.5 rounded-full bg-lavender" />
              )}
            </NavLink>
          ))}
        </nav>
        <div className="mt-auto p-4">
          <button
            type="button"
            className={`nav-item sidebar-nav-item w-full ${collapsed ? "lg:justify-center lg:px-0" : ""}`}
            onClick={() => setCollapsed((current) => !current)}
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            title={collapsed ? "Expand sidebar" : undefined}
          >
            {collapsed ? <ChevronRight size={17} /> : <ChevronLeft size={17} />}
            <span className={collapsed ? "lg:hidden" : ""}>Collapse sidebar</span>
          </button>
          <button
            type="button"
            className={`nav-item sidebar-nav-item mt-1 w-full ${collapsed ? "lg:justify-center lg:px-0" : ""}`}
            onClick={logout}
            title={collapsed ? "Sign out" : undefined}
          >
            <LogOut size={17} />
            <span className={collapsed ? "lg:hidden" : ""}>Sign out</span>
          </button>
          <div className={`sidebar-divider mt-4 flex items-center gap-3 border-t px-2 pt-4 ${collapsed ? "lg:justify-center" : ""}`}>
            <div className="user-avatar">{username?.slice(0, 1).toUpperCase() || "L"}</div>
            <div className={`min-w-0 flex-1 ${collapsed ? "lg:hidden" : ""}`}>
              <p className="truncate text-sm font-semibold text-[#e5ece7]">{username}</p>
              <p className="text-xs text-[#93a39a]">Workspace member</p>
            </div>
            {!collapsed && <Command size={15} className="text-[#93a39a]" />}
          </div>
        </div>
      </aside>

      <div className={`min-h-screen transition-[padding] duration-200 ${collapsed ? "lg:pl-[84px]" : "lg:pl-[264px]"}`}>
        <header className="app-header sticky top-0 z-20 flex h-[76px] items-center justify-between border-b px-4 sm:px-7 lg:px-9">
          <div className="flex items-center gap-3">
            <button
              className="icon-button border-0 bg-transparent lg:hidden"
              aria-label="Open navigation"
              onClick={() => setMobileOpen(true)}
            >
              <Menu size={20} />
            </button>
            <div>
              <p className="eyebrow hidden sm:block">Security workspace</p>
              <h2 className="mt-0.5 text-[15px] font-semibold text-main">{title}</h2>
            </div>
          </div>
          <div className="flex items-center gap-2 sm:gap-4">
            <ConnectionPill state={overallState} />
            <button
              type="button"
              className="icon-button"
              aria-label={`Switch to ${theme === "light" ? "dark" : "light"} theme`}
              title={`Switch to ${theme === "light" ? "dark" : "light"} theme`}
              onClick={toggleTheme}
            >
              {theme === "light" ? <Moon size={17} /> : <Sun size={17} />}
            </button>
            <div className="hidden h-8 border-l border-line sm:block" />
            <div className="hidden items-center gap-2 sm:flex">
              <div className="user-avatar">{username?.slice(0, 1).toUpperCase()}</div>
              <span className="max-w-28 truncate text-sm font-medium text-main">{username}</span>
            </div>
          </div>
        </header>
        <main className="mx-auto w-full max-w-[1500px] px-4 py-6 sm:px-7 sm:py-8 lg:px-10">
          <Outlet />
        </main>
      </div>
    </div>
  );
}

function ConnectionPill({ state }: { state: ConnectionState }) {
  const label = {
    live: "Live",
    connecting: "Connecting",
    reconnecting: "Reconnecting",
    offline: "Offline",
  }[state];
  return (
    <div className="connection-pill">
      <span className="connection-dot" data-state={state === "live" ? "connected" : state === "connecting" ? "connecting" : state} />
      <span>{label}</span>
    </div>
  );
}
