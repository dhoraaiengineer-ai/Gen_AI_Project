"use client";
// View: Keycloak sign-in (redirect; the password is only ever typed on Keycloak's page), or a
// role picker in mock mode.
import { API_MODE } from "@/lib/config";
import { label } from "@/lib/format";
import { MOCK_USERS } from "@/lib/mock";

const DEMO_USERS = [
  "risk@northwind.example.com",
  "pm@northwind.example.com",
  "compliance@northwind.example.com",
  "analyst@northwind.example.com",
  "fraud@northwind.example.com",
  "viewer@northwind.example.com",
  "admin@northwind.example.com",
  "pm@contoso.example.com",
  "consultant@shared.example.com",
];

interface Props {
  onSignIn: () => void;
  onMock: (role: string) => void;
  error: string | null;
}

export function LoginView({ onSignIn, onMock, error }: Props) {
  return (
    <main className="flex min-h-screen items-center justify-center px-4">
      <div className="w-full max-w-sm space-y-4 rounded-2xl border border-white/10 bg-panel p-8 shadow-xl">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Auronexa GovernAI</h1>
          <p className="mt-1 text-sm text-muted">Enterprise Agentic RAG &amp; AI Governance Platform</p>
        </div>
        {API_MODE === "mock" ? (
          <div className="space-y-2">
            <p className="text-sm text-muted">Mock mode — pick a role (no backend needed):</p>
            {MOCK_USERS.map((u) => (
              <button key={u.role} onClick={() => onMock(u.role)}
                className="w-full rounded-lg border border-white/10 px-3 py-2 text-left text-sm hover:border-accent">
                {label(u.role)} <span className="text-muted">· {u.email}</span>
              </button>
            ))}
          </div>
        ) : (
          <div className="space-y-4">
            {error && <p role="alert" className="text-sm text-bad">{error}</p>}
            <button onClick={onSignIn} className="w-full rounded-lg bg-accent px-3 py-2 font-medium text-ink hover:opacity-90">
              Sign in with Keycloak
            </button>
            <details className="text-xs text-muted">
              <summary className="cursor-pointer">Local demo accounts</summary>
              <ul className="mt-2 space-y-1">
                {DEMO_USERS.map((u) => <li key={u}><code>{u}</code></li>)}
              </ul>
              <p className="mt-2">Password: <code>KEYCLOAK_DEMO_USER_PASSWORD</code> in the root <code>.env</code>.</p>
            </details>
          </div>
        )}
        <p className="text-xs text-muted">Decision support only — not investment advice.</p>
      </div>
    </main>
  );
}
