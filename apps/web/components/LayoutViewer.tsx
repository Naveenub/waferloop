"use client";
// Layout viewer. KLayout renders on the server (GPL: a separate process behind apps/api/viewers.py); this component asks
// for PNGs of the visible window and handles drag to pan, wheel to zoom. Nothing from the layout is ever parsed here.
import { useCallback, useEffect, useRef, useState } from "react";
import { useSession } from "../lib/session";
import type { LayoutInfo } from "../lib/types";
import { asParams, fit, pan, window as viewWindow, zoom, type View } from "../lib/view";

const W = 900, H = 600, ASPECT = W / H;
const enc = (p: string) => encodeURIComponent(p);

export default function LayoutViewer({ base, path }: { base: string; path: string }) {
  const { api, blob } = useSession();
  const [info, setInfo] = useState<LayoutInfo | null>(null);
  const [view, setView] = useState<View | null>(null);
  const [src, setSrc] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [cursor, setCursor] = useState<string>("");
  const fitted = useRef<View | null>(null);
  const el = useRef<HTMLImageElement>(null);
  const drag = useRef<{ x: number; y: number } | null>(null);

  useEffect(() => {
    const ac = new AbortController();
    api<LayoutInfo>(`${base}/layout/info?path=${enc(path)}`, undefined, ac.signal)
      .then((i) => {
        setInfo(i);
        fitted.current = fit(i.bbox, ASPECT);
        setView(fitted.current);
      })
      .catch((e) => !ac.signal.aborted && setErr(String(e)));
    return () => ac.abort();
  }, [api, base, path]);

  // Fetch the picture for the current window, 120 ms after the last change; a newer request cancels the older one.
  useEffect(() => {
    if (!view) return;
    const ac = new AbortController();
    let url: string | null = null;
    const t = setTimeout(() => {
      setBusy(true);
      blob(`${base}/layout/render?path=${enc(path)}&${asParams(view, ASPECT, W, H)}`, ac.signal)
        .then((b) => {
          url = URL.createObjectURL(b);
          setSrc((old) => {
            if (old) URL.revokeObjectURL(old);
            return url;
          });
          setErr(null);
        })
        .catch((e) => !ac.signal.aborted && setErr(String(e)))
        .finally(() => !ac.signal.aborted && setBusy(false));
    }, 120);
    return () => {
      clearTimeout(t);
      ac.abort();
    };
  }, [blob, base, path, view]);

  useEffect(() => () => setSrc((old) => (old && URL.revokeObjectURL(old), null)), []);

  const zoomAt = useCallback((factor: number, fx = 0.5, fy = 0.5) => {
    setView((v) => (v && fitted.current ? zoom(v, ASPECT, factor, fx, fy, fitted.current) : v));
  }, []);

  // React registers wheel listeners as passive, so preventDefault (stop the page scrolling) needs a native listener.
  useEffect(() => {
    const n = el.current;
    if (!n) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const r = n.getBoundingClientRect();
      zoomAt(Math.exp(-e.deltaY * 0.002), (e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height);
    };
    n.addEventListener("wheel", onWheel, { passive: false });
    return () => n.removeEventListener("wheel", onWheel);
  }, [zoomAt, src]);

  const onMove = (e: React.PointerEvent<HTMLImageElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    if (drag.current) {
      const k = W / r.width; // CSS pixels -> picture pixels
      const dx = (e.clientX - drag.current.x) * k, dy = (e.clientY - drag.current.y) * k;
      drag.current = { x: e.clientX, y: e.clientY };
      setView((v) => (v ? pan(v, ASPECT, dx, dy, W) : v));
    }
    if (view) {
      const [x0, y0, x1, y1] = viewWindow(view, ASPECT);
      const x = x0 + ((e.clientX - r.left) / r.width) * (x1 - x0), y = y1 - ((e.clientY - r.top) / r.height) * (y1 - y0);
      setCursor(`${x.toFixed(2)}, ${y.toFixed(2)} µm`);
    }
  };

  if (err && !info) return <p className="mut">Layout viewer: {err}</p>;
  return (
    <div className="viewer">
      <div className="row">
        <strong>{path}</strong>
        {info && <span className="mut">top {info.top_cell} · {info.layers.length} layers · {(info.bbox[2] - info.bbox[0]).toFixed(1)} × {(info.bbox[3] - info.bbox[1]).toFixed(1)} µm</span>}
      </div>
      <div className="row">
        <button onClick={() => zoomAt(2)} disabled={!view}>Zoom in</button>
        <button onClick={() => zoomAt(0.5)} disabled={!view}>Zoom out</button>
        <button onClick={() => setView(fitted.current)} disabled={!view}>Fit</button>
        <span className="mut">{cursor}</span>
      </div>
      {src ? (
        // eslint-disable-next-line @next/next/no-img-element
        <img
          ref={el}
          src={src}
          width={W}
          height={H}
          alt={`Layout of ${path}`}
          className={busy ? "canvas busy" : "canvas"}
          draggable={false}
          onPointerDown={(e) => {
            e.currentTarget.setPointerCapture(e.pointerId);
            drag.current = { x: e.clientX, y: e.clientY };
          }}
          onPointerUp={() => (drag.current = null)}
          onPointerCancel={() => (drag.current = null)}
          onPointerMove={onMove}
        />
      ) : (
        <p className="mut">{busy || !err ? "Rendering…" : ""}</p>
      )}
      {err && <p className="mut">{err}</p>}
    </div>
  );
}
