import { Moon, ShieldCheck, Sun, Waves } from "lucide-react";
import { useTheme } from "../contexts/ThemeContext";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";

export function AuthShell({
  title,
  description,
  children,
  footer,
}: {
  title: string;
  description: string;
  children: ReactNode;
  footer: ReactNode;
}) {
  const { theme, toggleTheme } = useTheme();
  return (
    <main className="auth-page">
      <section className="auth-visual hidden lg:flex">
        <Link to="/login" className="auth-brand">
          <span className="brand-mark"><Waves size={20} strokeWidth={1.7} /></span>
          <span className="wordmark">Lighthouse</span>
        </Link>
        <div className="auth-visual-content">
          <span className="mb-6 grid h-12 w-12 place-items-center rounded-xl border border-white/10 bg-white/5 text-[#c1d4c6]">
            <ShieldCheck size={23} strokeWidth={1.7} />
          </span>
          <p className="eyebrow !text-[#a7c2ad]">Clarity in every signal</p>
          <h1>
            Bring your event signals and alert response into one clear,
            thoughtful workspace.
          </h1>
        </div>
      </section>
      <section className="auth-form-side flex-1">
          <button
            type="button"
            className="icon-button auth-theme-toggle"
            aria-label={`Switch to ${theme === "light" ? "dark" : "light"} theme`}
            title={`Switch to ${theme === "light" ? "dark" : "light"} theme`}
            onClick={toggleTheme}
          >
            {theme === "light" ? <Moon size={18} /> : <Sun size={18} />}
          </button>
        <div className="auth-form">
          <Link to="/login" className="auth-mobile-brand">
            <span className="brand-mark"><Waves size={19} /></span>
            <span className="wordmark">Lighthouse</span>
          </Link>
          <p className="eyebrow">Welcome to Lighthouse</p>
          <h2>{title}</h2>
          <p>{description}</p>
          {children}
          <div className="mt-7 text-center text-sm text-muted">{footer}</div>
          <p className="mt-10 text-center text-xs text-muted">
            Protected workspace · Your data stays scoped to your account
          </p>
        </div>
      </section>
    </main>
  );
}
