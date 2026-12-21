"use client";
import { useEffect, useRef, useState } from "react";
import { useSession } from "../lib/session";
import type { Artifact, DesignRun, Viewers } from "../lib/types";
import Approvals from "./Approvals";
import LayoutViewer from "./LayoutViewer";
import WaveformViewer from "./WaveformViewer";

const SPEC = `{"block":{"name":"","top":"","source":"git:owner/repo","rev":"","files":[],"clock_port":"clk","clock_period_ns":10},"pdk":"sky130"}`;
const WAVES = [".vcd", ".fst", ".ghw"];
const ext = (p: string) => p.slice(p.lastIndexOf(".")).toLowerCase();
const url = (base: string, rid: string, path: string) => `${base}/${rid}/artifacts/${path.split("/").map(encodeURIComponent).join("/")}`;

export default function DesignRuns({ tenant }: { tenant: string }) {
  const { api, blob } = useSession();
  const [project, setProject] = useState("");
  const [spec, setSpec] = useState(SPEC);
  const [status, setStatus] = useState("");
  const [run, setRun] = useState<{ base: string; id: string } | null>(null);
  const [result, setResult] = useState<DesignRun["result"]>(null);
  const [files, setFiles] = useState<Artifact[]>([]);
  const [open, setOpen] = useState<string | null>(null);
  const [viewers, setViewers] = useState<Viewers | null>(null);
  const [done, setDone] = useState(false);
  const token = useRef(0); // a newer submit cancels the older poll loop

  useEffect(() => void api<Viewers>("/v1/viewers").then(setViewers).catch(() => setViewers({ layout: false, waveform: false })), [api]);

  const download = async (u: string, name: string) => {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(await blob(u));
    a.download = name;
    a.click();
    URL.revokeObjectURL(a.href);
  };

  const start = async () => {
    const mine = ++token.current;
    setRun(null); setResult(null); setFiles([]); setOpen(null); setDone(false);
    try {
      if (!project.trim()) throw new Error("enter a project id");
      const base = `/v1/tenants/${encodeURIComponent(tenant)}/projects/${encodeURIComponent(project.trim())}/designs`;
      const r = await api<DesignRun>(base, JSON.parse(spec));
      setRun({ base, id: r.run_id });
      for (;;) {
        const j = await api<DesignRun>(`${base}/${r.run_id}`);
        if (mine !== token.current) return;
        const waiting = j.status === "RUNNING" && j.result !== null; // flow finished, release decision pending
        setStatus(`${r.run_id}: ${waiting ? "awaiting release approval" : j.status}`);
        if (j.status !== "RUNNING" || waiting) {
          setResult(j.result);
          setFiles(await api<Artifact[]>(`${base}/${r.run_id}/artifacts`));
          setDone(j.status === "COMPLETED" || waiting);
          return;
        }
        await new Promise((res) => setTimeout(res, 3000));
      }
    } catch (e) {
      if (mine === token.current) setStatus(String(e));
    }
  };

  return (
    <div>
      <h2>Design run</h2>
      <p className="mut">Block spec (JSON) for the project id below; the PDK is part of the spec.</p>
      <div className="row">
        <input value={project} onChange={(e) => setProject(e.target.value)} placeholder="project id" maxLength={128} aria-label="project id" />
        <button onClick={start}>Start design run</button>
      </div>
      <textarea rows={10} value={spec} onChange={(e) => setSpec(e.target.value)} aria-label="design spec" />
      <p className="mut">{status}</p>
      {result && <pre>{JSON.stringify(result, null, 2)}</pre>}
      {run && files.length > 0 && (
        <ul>
          {files.map((f) => {
            const e = ext(f.path), name = f.path.split("/").pop() ?? f.path;
            const view = e === ".gds" ? viewers?.layout : WAVES.includes(e) ? viewers?.waveform : false;
            return (
              <li key={f.path} className="row">
                <button onClick={() => download(url(run.base, run.id, f.path), name).catch((x) => setStatus(String(x)))}>{`${f.path} (${f.size} B)`}</button>
                {view && <button onClick={() => setOpen(open === f.path ? null : f.path)}>{open === f.path ? "Close viewer" : e === ".gds" ? "View layout" : "View waveform"}</button>}
              </li>
            );
          })}
        </ul>
      )}
      {run && open && ext(open) === ".gds" && <LayoutViewer key={open} base={`${run.base}/${run.id}`} path={open} />}
      {run && open && WAVES.includes(ext(open)) && <WaveformViewer key={open} url={url(run.base, run.id, open)} name={open} />}
      {run && done && <Approvals base={run.base} runId={run.id} />}
    </div>
  );
}
