"use client";
// View: explicit tenant choice for users who belong to several tenants (CLAUDE.md MT-2.6). The
// list comes from the API (the user's own memberships); the API re-verifies the choice on every
// request, so picking here grants nothing by itself.
import { label } from "@/lib/format";
import type { MyTenant } from "@/types";

interface Props {
  tenants: MyTenant[];
  onChoose: (tenantId: string) => void;
  onSignOut: () => void;
}

export function TenantPicker({ tenants, onChoose, onSignOut }: Props) {
  return (
    <main className="flex min-h-screen items-center justify-center px-4">
      <div className="w-full max-w-sm space-y-4 rounded-2xl border border-white/10 bg-panel p-8 shadow-xl">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Choose a workspace</h1>
          <p className="mt-1 text-sm text-muted">You belong to several organisations. Data never mixes between them.</p>
        </div>
        <div className="space-y-2">
          {tenants.map((t) => (
            <button key={t.tenantId} onClick={() => onChoose(t.tenantId)}
              className="w-full rounded-lg border border-white/10 px-3 py-2 text-left text-sm hover:border-accent">
              {t.name} <span className="text-muted">· {label(t.role)}</span>
            </button>
          ))}
        </div>
        <button onClick={onSignOut} className="text-xs text-muted underline">Sign out</button>
      </div>
    </main>
  );
}
