import { useCallback, useEffect, useRef, useState } from "react";
import { WORD } from "./util.js";

// One small hook for every page: loading / error / data, with retry. A late response from an old request is ignored.
export function useFetch(fn, deps) {
  const [s, setS] = useState({ data: null, err: "", loading: true });
  const n = useRef(0);
  const run = useCallback(() => {
    const id = ++n.current;
    setS((x) => ({ ...x, err: "", loading: true }));
    Promise.resolve().then(fn).then(
      (data) => { if (id === n.current) setS({ data, err: "", loading: false }); },
      (e) => { if (id === n.current) setS((x) => ({ data: x.data, err: e.message || "Something went wrong", loading: false })); },
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  useEffect(() => { run(); }, [run]);
  return { ...s, reload: run };
}

export function Skeleton({ h = 16, w = "100%", lines = 1 }) {
  return (
    <div aria-hidden="true">
      {Array.from({ length: lines }, (_, i) => <div key={i} className="skel" style={{ height: h, width: i === lines - 1 && lines > 1 ? "60%" : w }} />)}
    </div>
  );
}

export function ErrorBox({ msg, onRetry }) {
  return (
    <div className="state state-err" role="alert">
      <b>This did not load</b>
      <span>{msg}</span>
      {onRetry && <button className="ghost" onClick={onRetry}>Try again</button>}
    </div>
  );
}

export function Empty({ title, hint, children }) {
  return (
    <div className="state">
      <Hex size={34} tone="empty" />
      <b>{title}</b>
      {hint && <span>{hint}</span>}
      {children}
    </div>
  );
}

// A hexagon: the product's one repeated shape (logo, band counts, empty states).
export function Hex({ size = 40, tone = "good", children }) {
  return (
    <span className={`hex hex-${tone}`} style={{ width: size, height: size * 1.1547 }}>
      <svg viewBox="0 0 100 115.47" width="100%" height="100%" aria-hidden="true"><polygon points="50,0 100,28.87 100,86.6 50,115.47 0,86.6 0,28.87" /></svg>
      {children != null && <i style={{ fontSize: size * 0.4 }}>{children}</i>}
    </span>
  );
}

export function Pill({ kind, children }) {
  return <span className={`pill ${kind}`}>{children ?? WORD[kind] ?? kind}</span>;
}

// Score as a ring: the number is the thing, the colour is the band.
export function Ring({ value, band, size = 96 }) {
  const r = 42, c = 2 * Math.PI * r, v = value == null ? 0 : Math.max(0, Math.min(100, value));
  return (
    <div className="ring" style={{ width: size, height: size }}>
      <svg viewBox="0 0 100 100" width="100%" height="100%" aria-hidden="true">
        <circle cx="50" cy="50" r={r} className="ring-bg" />
        <circle cx="50" cy="50" r={r} className={`ring-fg ${band || "unknown"}`} strokeDasharray={`${(v / 100) * c} ${c}`} transform="rotate(-90 50 50)" />
      </svg>
      <b>{value == null ? "-" : Math.round(value)}</b>
    </div>
  );
}

// Short confirmation message that fades by itself. Say what happened, in a sentence.
export function useToast() {
  const [msg, setMsg] = useState("");
  const t = useRef(null);
  const show = useCallback((m) => { setMsg(m); clearTimeout(t.current); t.current = setTimeout(() => setMsg(""), 5000); }, []);
  const node = msg ? <div className="toast" role="status" onClick={() => setMsg("")}>{msg}</div> : null;
  return [show, node];
}

// Two-step safety for things that cannot be undone.
export const confirmIt = (text) => window.confirm(text);