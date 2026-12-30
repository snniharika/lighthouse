import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { clearToken, saveToken } from "../lib/api";

interface AuthValue {
  username: string | null;
  isAuthenticated: boolean;
  signIn: (token: string, username: string) => void;
  signOut: () => void;
}

const AuthContext = createContext<AuthValue | null>(null);

function storedUsername(): string | null {
  try {
    return sessionStorage.getItem("lighthouse-username");
  } catch {
    return null;
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [username, setUsername] = useState<string | null>(storedUsername);

  const signOut = useCallback(() => {
    clearToken();
    sessionStorage.removeItem("lighthouse-username");
    setUsername(null);
  }, []);

  const signIn = useCallback((token: string, name: string) => {
    saveToken(token);
    sessionStorage.setItem("lighthouse-username", name);
    setUsername(name);
  }, []);

  useEffect(() => {
    window.addEventListener("lighthouse:unauthorized", signOut);
    return () => window.removeEventListener("lighthouse:unauthorized", signOut);
  }, [signOut]);

  const value = useMemo(
    () => ({ username, isAuthenticated: Boolean(username), signIn, signOut }),
    [username, signIn, signOut],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth must be used inside AuthProvider");
  return value;
}
