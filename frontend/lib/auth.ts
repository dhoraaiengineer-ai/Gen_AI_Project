// Model: Keycloak sign-in (OIDC Authorization Code + PKCE S256) for the public `auronexa-web`
// client (ADR-042). The browser holds no client secret. Tokens live in sessionStorage for this tab
// only and are short-lived (5 min, refreshed with rotating refresh tokens). The API verifies every
// token and resolves tenant + role server-side; nothing here is an authorization decision.
import { UserManager, WebStorageStateStore } from "oidc-client-ts";

export const KEYCLOAK_ISSUER = process.env.NEXT_PUBLIC_KEYCLOAK_ISSUER ?? "http://127.0.0.1:8180/realms/auronexa";
export const KEYCLOAK_CLIENT_ID = process.env.NEXT_PUBLIC_KEYCLOAK_CLIENT_ID ?? "auronexa-web";

let manager: UserManager | null = null;

export function userManager(): UserManager {
  if (!manager) {
    const origin = window.location.origin;
    manager = new UserManager({
      authority: KEYCLOAK_ISSUER,
      client_id: KEYCLOAK_CLIENT_ID,
      redirect_uri: `${origin}/`,
      post_logout_redirect_uri: `${origin}/`,
      response_type: "code", // + PKCE (oidc-client-ts always sends an S256 challenge)
      scope: "openid profile email",
      userStore: new WebStorageStateStore({ store: window.sessionStorage }),
      automaticSilentRenew: true,
    });
  }
  return manager;
}

/** True when the current URL is Keycloak's redirect back to us with an authorization code. */
export function isSignInCallback(): boolean {
  const params = new URLSearchParams(window.location.search);
  return params.has("code") && params.has("state");
}
