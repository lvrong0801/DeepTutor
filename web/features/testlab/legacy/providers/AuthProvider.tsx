"use client";

import { createContext, useContext, useState, useEffect, useCallback, ReactNode } from "react";
import { usePathname } from "next/navigation";

interface UserInfo {
  id: string;
  email: string;
  username: string;
  is_active: boolean;
  /** RBAC Phase-C:后端 /auth/me 已带 role(默认 "user",admin 时 "admin");老版本后端省略时回退 "user"。 */
  role?: "admin" | "user";
  is_admin?: boolean;
}

interface AuthContextValue {
  user: UserInfo | null;
  isLoading: boolean;
  isAuthenticated: boolean;
  langgraphToken: string | null;
  login: (email: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [user, setUser] = useState<UserInfo | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [langgraphToken, setLanggraphToken] = useState<string | null>(null);

  const fetchLanggraphToken = useCallback(async () => {
    try {
      const res = await fetch("/api/v2/auth/token", { credentials: "include" });
      if (res.ok) {
        const data = await res.json();
        setLanggraphToken(data.access_token);
        return data.access_token;
      }
    } catch {
      // ignore
    }
    return null;
  }, []);

  useEffect(() => {
    const checkSession = async () => {
      if (!pathname || pathname === "/login") {
        setIsLoading(false);
        return;
      }
      try {
        const res = await fetch("/api/v2/auth/me", { credentials: "include" });
        const data = await res.json();
        if (data?.authenticated) {
          setUser(data);
          await fetchLanggraphToken();
        } else {
          setUser(null);
          setLanggraphToken(null);
        }
      } catch {
        setUser(null);
      } finally {
        setIsLoading(false);
      }
    };
    checkSession();
  }, [fetchLanggraphToken, pathname]);

  useEffect(() => {
    if (!user) return;
    const interval = setInterval(async () => {
      try {
        const res = await fetch("/api/v2/auth/refresh", {
          method: "POST",
          credentials: "include",
        });
        if (res.ok) {
          const data = await res.json();
          setLanggraphToken(data.access_token);
        }
      } catch {
        // ignore refresh failures
      }
    }, 30 * 60 * 1000); // 每 30 分钟续期
    return () => clearInterval(interval);
  }, [user]);

  const login = useCallback(async (email: string, password: string) => {
    const res = await fetch("/api/v2/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "include",
      body: JSON.stringify({ email, password }),
    });

    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error((data as any)?.detail || "登录失败");
    }

    const data = await res.json();
    setUser(data.user);
    await fetchLanggraphToken();
  }, [fetchLanggraphToken]);

  const logout = useCallback(async () => {
    await fetch("/api/v2/auth/logout", {
      method: "POST",
      credentials: "include",
    });
    setUser(null);
    setLanggraphToken(null);
  }, []);

  return (
    <AuthContext.Provider
      value={{
        user,
        isLoading,
        isAuthenticated: !!user,
        langgraphToken,
        login,
        logout,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error("useAuth must be used within an AuthProvider");
  }
  return context;
}
