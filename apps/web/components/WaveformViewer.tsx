"use client";
// Waveform viewer: Surfer (a WASM app) in an iframe from this same origin (/viewers/surfer/, see apps/api/main.py). The
// waveform is fetched with the Bearer token here and handed to Surfer as a blob: URL through its `load_url` parameter,
// so Surfer never needs credentials and the artifact route stays authenticated.
import { useEffect, useState } from "react";
import { useSession } from "../lib/session";

const SURFER = process.env.NEXT_PUBLIC_SURFER_URL ?? "/viewers/surfer/index.html";

export default function WaveformViewer({ url, name }: { url: string; name: string }) {
  const { blob } = useSession();
  const [frame, setFrame] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    const ac = new AbortController();
    let obj: string | null = null;
    blob(url, ac.signal)
      .then((b) => {
        obj = URL.createObjectURL(b);
        setFrame(`${SURFER}?load_url=${encodeURIComponent(obj)}`);
      })
      .catch((e) => !ac.signal.aborted && setErr(String(e)));
    return () => {
      ac.abort();
      if (obj) URL.revokeObjectURL(obj);
    };
  }, [blob, url]);

  if (err) return <p className="mut">Waveform viewer: {err}</p>;
  if (!frame) return <p className="mut">Loading {name}…</p>;
  return (
    <div className="viewer">
      <strong>{name}</strong>
      <iframe className="frame" title={`Surfer: ${name}`} src={frame} sandbox="allow-scripts allow-same-origin" />
    </div>
  );
}
