"use client";
import Overview from "../components/Overview";
import Tenant from "../components/Tenant";
import { SessionProvider, useSession } from "../lib/session";

function Account() {
  const { ready, configured, me, error, signIn, signOut } = useSession();
  if (!ready) return <div className="mut">Loading…</div>;
  if (!configured) return <div className="mut">{error ?? "Sign-in is not configured on this server."}</div>;
  if (!me) {
    return (
      <div className="row">
        <button onClick={() => void signIn()}>Sign in</button>
        {error && <span className="mut">{error}</span>}
      </div>
    );
  }
  return (
    <>
      <div className="row">
        <span className="mut">{`${me.sub} · tenant ${me.tenant_id} · ${me.roles.join(", ") || "no roles"}`}</span>
        <button onClick={signOut}>Sign out</button>
      </div>
      <Tenant tenant={me.tenant_id} />
    </>
  );
}

export default function Page() {
  return (
    <SessionProvider>
      <h1>waferloop</h1>
      <p className="mut">Spec to verified GDSII on open PDKs, plus fab copilots.</p>
      <h2>Account</h2>
      <Account />
      <Overview />
    </SessionProvider>
  );
}
