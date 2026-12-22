"use client";
// Presenter: Keycloak session (or a mock role in mock mode), the user's tenant choice and their
// profile, shared by every page through context (ADR-042). The API decides tenant and role from
// server-side memberships; this only remembers which of the user's own tenants they picked.
import type { User } from "oidc-client-ts";
import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";

import { api, setTenant } from "@/lib/api";
import { isSignInCallback, userManager } from "@/lib/auth";
import { API_MODE } from "@/lib/config";
import { setMockRole } from "@/lib/mock";
import type { Me, MyTenant } from "@/types";

const TENANT_KEY = "auronexa.tenant"; // per tab (sessionStorage), never trusted by the API

export interface SessionState {
  token: string | null;
  me: Me | null;
  tenants: MyTenant[] | null; // null until loaded; >1 means the user must choose
  tenantId: string | null;
  loading: boolean;
  error: string | null;
  signIn: () => Promise<void>;
  signInMock: (role: string) => void;
  chooseTenant: (tenantId: string) => void;
  signOut: () => Promise<void>;
  can: (permission: string) => boolean;
}

const SessionContext = createContext<SessionState | null>(null);

export function useSession(): SessionState {
  const value = useContext(SessionContext);
  if (!value) throw new Error("useSession must be used inside <SessionProvider>");
  return value;
}

function storedTenant(): string | null {
  try {
    return window.sessionStorage.getItem(TENANT_KEY);
  } catch {
    return null;
  }
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [mockToken, setMockToken] = useState<string | null>(null);
  const [tenants, setTenants] = useState<{ token: string; list: MyTenant[] } | null>(null);
  const [tenantId, setTenantId] = useState<string | null>(null);
  const [profile, setProfile] = useState<{ token: string; tenant: string | null; me: Me } | null>(null);
  const [loading, setLoading] = useState(API_MODE !== "mock");
  const [error, setError] = useState<string | null>(null);

  // Restore or complete the Keycloak sign-in, and follow token renewals.
  useEffect(() => {
    if (API_MODE === "mock") return;
    const um = userManager();
    const restore = isSignInCallback()
      ? um.signinRedirectCallback().then((u) => {
          window.history.replaceState({}, "", window.location.pathname); // drop code + state
          return u;
        })
      : um.getUser();
    restore
      .then((u) => setUser(u && !u.expired ? u : null))
      .catch((e: Error) => setError(`Sign-in failed: ${e.message}`))
      .finally(() => setLoading(false));
    const loaded = (u: User) => setUser(u);
    const gone = () => setUser(null);
    um.events.addUserLoaded(loaded);
    um.events.addUserSignedOut(gone);
    um.events.addAccessTokenExpired(gone);
    return () => {
      um.events.removeUserLoaded(loaded);
      um.events.removeUserSignedOut(gone);
      um.events.removeAccessTokenExpired(gone);
    };
  }, []);

  const token = API_MODE === "mock" ? mockToken : (user?.access_token ?? null);

  // Which tenants may this user act in? One → use it; several → the user chooses.
  useEffect(() => {
    if (!token || API_MODE === "mock") return;
    let cancelled = false;
    setTenant(null);
    api
      .myTenants(token)
      .then((list) => {
        if (cancelled) return;
        setTenants({ token, list });
        const remembered = storedTenant();
        const pick = list.length === 1 ? list[0].tenantId : list.find((t) => t.tenantId === remembered)?.tenantId;
        setTenantId(pick ?? null);
        setTenant(pick ?? null);
        if (list.length === 0) setError("Your account has no active tenant membership.");
      })
      .catch((e: Error) => {
        if (!cancelled) setError(e.message);
      });
    return () => {
      cancelled = true;
    };
  }, [token]);

  // Profile for the chosen tenant (role and permissions come from the server).
  useEffect(() => {
    if (!token) return;
    if (API_MODE !== "mock" && !tenantId) return;
    let cancelled = false;
    api
      .me(token)
      .then((me) => {
        if (!cancelled) setProfile({ token, tenant: tenantId, me });
      })
      .catch((e: Error) => {
        if (!cancelled) setError(e.message);
      });
    return () => {
      cancelled = true;
    };
  }, [token, tenantId]);

  const signIn = useCallback(async () => {
    setError(null);
    await userManager().signinRedirect();
  }, []);

  const signInMock = useCallback((role: string) => {
    setMockRole(role);
    setMockToken(`mock-${role}`);
  }, []);

  const chooseTenant = useCallback((id: string) => {
    try {
      window.sessionStorage.setItem(TENANT_KEY, id);
    } catch {
      // storage unavailable: the choice lasts for this page only
    }
    setTenant(id);
    setTenantId(id);
    setProfile(null);
  }, []);

  const signOut = useCallback(async () => {
    setProfile(null);
    setTenants(null);
    setTenantId(null);
    setTenant(null);
    try {
      window.sessionStorage.removeItem(TENANT_KEY);
    } catch {
      // ignore
    }
    if (API_MODE === "mock") setMockToken(null);
    else await userManager().signoutRedirect();
  }, []);

  // Derived, not stored: data only counts while it belongs to the current token and tenant.
  const me = profile && profile.token === token && (API_MODE === "mock" || profile.tenant === tenantId) ? profile.me : null;
  const tenantList = tenants && tenants.token === token ? tenants.list : null;
  const can = useCallback((permission: string) => Boolean(me?.permissions.includes(permission)), [me]);

  return (
    <SessionContext.Provider
      value={{ token, me, tenants: tenantList, tenantId, loading, error, signIn, signInMock, chooseTenant, signOut, can }}
    >
      {children}
    </SessionContext.Provider>
  );
}
