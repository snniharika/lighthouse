import { Eye, EyeOff, LockKeyhole} from "lucide-react";
import { useState, type FormEvent } from "react";
import { Link, Navigate, useLocation, useNavigate } from "react-router-dom";
import { AuthShell } from "../components/AuthShell";
import { Button, ErrorNotice, FormField } from "../components/ui";
import { useAuth } from "../contexts/AuthContext";
import { api, formatApiError } from "../lib/api";

export function LoginPage() {
  const { isAuthenticated, signIn } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const registered = (location.state as { registered?: boolean } | null)?.registered;
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  if (isAuthenticated) return <Navigate to="/" replace />;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setLoading(true);
    try {
      const response = await api.login(username.trim(), password);
      signIn(response.access_token, username.trim());
      navigate("/", { replace: true });
    } catch (err) {
      setError(formatApiError(err));
    } finally {
      setLoading(false);
    }
  }

  return (
    <AuthShell
      title="Sign in"
      description="Enter your account details to continue to your security workspace."
      footer={
        <>
          New to Lighthouse?{" "}
          <Link to="/register" className="font-semibold text-main hover:underline">
            Create an account
          </Link>
        </>
      }
    >
      <form onSubmit={submit} className="space-y-5">
      {registered && (
        <div role="status" className="rounded-xl border border-sage/30 bg-sage/10 px-4 py-3 text-sm font-medium text-[#52705b] dark:text-sage">
          Your account is ready. Sign in to open your workspace.
        </div>
      )}
        {error && <ErrorNotice message={error} />}
        <FormField
          label="Username"
          name="username"
          placeholder="Your username"
          autoComplete="username"
          value={username}
          onChange={(e) => setUsername(e.target.value)}
          minLength={1}
          required
        />
        <div>
          <label htmlFor="password" className="mb-2 block text-sm font-medium text-main">
            Password
          </label>
          <div className="relative">
            <LockKeyhole size={17} className="field-icon" />
            <input
              id="password"
              name="password"
              type={showPassword ? "text" : "password"}
              className="field-control field-control-icon pr-12"
              placeholder="Enter your password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
            <button
              type="button"
              className="field-trailing"
              aria-label={showPassword ? "Hide password" : "Show password"}
              onClick={() => setShowPassword((current) => !current)}
            >
              {showPassword ? <EyeOff size={17} /> : <Eye size={17} />}
            </button>
          </div>
        </div>
        <Button type="submit" className="w-full" disabled={loading}>
          {loading ? "Signing in..." : "Sign in to Lighthouse"}
        </Button>
      </form>
    </AuthShell>
  );
}
