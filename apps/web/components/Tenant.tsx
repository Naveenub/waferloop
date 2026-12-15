"use client";
import { useState } from "react";
import { useSession } from "../lib/session";
import DesignRuns from "./DesignRuns";

export default function Tenant({ tenant }: { tenant: string }) {
  const { api } = useSession();
  const [project, setProject] = useState("");
  const [out, setOut] = useState("");
  const show = (p: Promise<unknown>) => p.then((v) => setOut(JSON.stringify(v, null, 2))).catch((e) => setOut(String(e)));
  const t = encodeURIComponent(tenant);
  return (
    <div>
      <div className="row">
        <button onClick={() => show(api(`/v1/tenants/${t}/audit?limit=50`))}>Audit log of my tenant</button>
        <input value={project} onChange={(e) => setProject(e.target.value)} placeholder="project id" maxLength={128} aria-label="project id to check" />
        <button onClick={() => project.trim() && show(api(`/v1/tenants/${t}/projects/${encodeURIComponent(project.trim())}`))}>Check project access</button>
      </div>
      {out && <pre className="mut">{out}</pre>}
      <DesignRuns tenant={tenant} />
    </div>
  );
}
