"use client";
import { useCallback, useEffect, useState } from "react";
import { useSession } from "../lib/session";
import type { Approval } from "../lib/types";

// Human gates: list the decisions on a run and let an approver decide the release gate (the API refuses anyone else).
export default function Approvals({ base, runId }: { base: string; runId: string }) {
  const { api } = useSession();
  const [done, setDone] = useState<Approval[] | null>(null);
  const [reason, setReason] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const refresh = useCallback(() => api<Approval[]>(`${base}/${runId}/approvals`).then(setDone).catch((e) => setErr(String(e))), [api, base, runId]);
  useEffect(() => void refresh(), [refresh]);
  const decide = (decision: "approved" | "rejected") => async () => {
    try {
      await api(`${base}/${runId}/approvals/release`, { decision, reason: reason.trim() || null });
      setErr(null);
      await refresh();
    } catch (e) {
      setErr(String(e));
    }
  };
  return (
    <div>
      <h3>Approvals</h3>
      <ul>
        {(done ?? []).map((a) => (
          <li key={a.gate}>{`${a.gate}: ${a.decision} by ${a.decided_by} at ${a.decided_at}${a.reason ? ` (${a.reason})` : ""}`}</li>
        ))}
      </ul>
      {done && !done.some((a) => a.gate === "release") && (
        <div className="row">
          <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="reason (required to reject)" maxLength={256} aria-label="approval reason" />
          <button onClick={decide("approved")}>Approve release</button>
          <button onClick={decide("rejected")}>Reject release</button>
        </div>
      )}
      {err && <p className="mut">{err}</p>}
    </div>
  );
}
