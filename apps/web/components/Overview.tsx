"use client";
import { useEffect, useState } from "react";
import type { Checklist, Pdk } from "../lib/types";

// Public repo metadata: PDKs and phase checklist progress (no token needed).
export default function Overview() {
  const [pdks, setPdks] = useState<string>("Loading…");
  const [lists, setLists] = useState<Checklist[] | string>("Loading…");
  useEffect(() => {
    fetch("/v1/pdks").then((r) => r.json() as Promise<Pdk[]>).then((p) => setPdks(p.map((x) => x.key).join(", "))).catch((e) => setPdks(String(e)));
    fetch("/v1/checklists").then((r) => r.json() as Promise<Checklist[]>).then(setLists).catch((e) => setLists(String(e)));
  }, []);
  return (
    <>
      <h2>PDKs</h2>
      <p className="mut">{pdks}</p>
      <h2>Phase checklists</h2>
      {typeof lists === "string" ? (
        <p className="mut">{lists}</p>
      ) : (
        lists.map((c) => (
          <details key={c.phase}>
            <summary>{`${c.phase}: ${c.done} done, ${c.open} open. ${c.title}`}</summary>
            <ul>
              {c.items.map((i, n) => (
                <li key={n} className={i.done ? "done" : "open"}>{(i.done ? "[x] " : "[ ] ") + i.text}</li>
              ))}
            </ul>
          </details>
        ))
      )}
    </>
  );
}
