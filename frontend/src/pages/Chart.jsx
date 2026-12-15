import { useRef, useState } from "react";
import { WORD } from "../util.js";

// Hand-drawn SVG line chart (no chart library = nothing extra to install or break).
// Gaps: snapshots with no score (standby / sensor fault) BREAK the line instead of drawing a fake 0.
// Hover (mouse) or touch shows the nearest real reading.
export default function Chart({ points, height = 240 }) {
  const W = 640, H = height, L = 30, R = 10, T = 10, B = 24;
  const [hov, setHov] = useState(null);
  const box = useRef(null);
  if (!points.length) return <div className="state"><b>Nothing to show yet</b><span>The chart fills in once we have rated this equipment.</span></div>;

  const t0 = new Date(points[0].ts).getTime(), t1 = new Date(points.at(-1).ts).getTime() || t0 + 1;
  const x = (ts) => L + ((new Date(ts).getTime() - t0) / Math.max(1, t1 - t0)) * (W - L - R);
  const y = (v) => T + (1 - v / 100) * (H - T - B);
  const segs = []; let cur = [];
  points.forEach((p) => { if (p.score == null) { if (cur.length) segs.push(cur); cur = []; } else cur.push(p); });
  if (cur.length) segs.push(cur);
  const scored = points.filter((p) => p.score != null);
  const fmt = (ts) => new Date(ts).toLocaleDateString(undefined, { month: "short", day: "numeric" });

  function move(e) {
    const r = box.current.getBoundingClientRect();
    const cx = (e.touches ? e.touches[0].clientX : e.clientX) - r.left;
    const px = (cx / r.width) * W;
    let best = null, d = 1e9;
    scored.forEach((p) => { const dd = Math.abs(x(p.ts) - px); if (dd < d) { d = dd; best = p; } });
    setHov(best);
  }

  return (
    <div className="chart" ref={box} onMouseMove={move} onMouseLeave={() => setHov(null)} onTouchStart={move} onTouchMove={move} onTouchEnd={() => setHov(null)}>
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Health over time, higher is better">
        <rect className="ch-good" x={L} y={y(100)} width={W - L - R} height={y(70) - y(100)} />
        <rect className="ch-watch" x={L} y={y(70)} width={W - L - R} height={y(40) - y(70)} />
        <rect className="ch-crit" x={L} y={y(40)} width={W - L - R} height={y(0) - y(40)} />
        {[0, 40, 70, 100].map((v) => <g key={v}><line className="ch-grid" x1={L} x2={W - R} y1={y(v)} y2={y(v)} /><text className="ch-lab" x={2} y={y(v) + 4}>{v}</text></g>)}
        {segs.map((s, i) => s.length === 1
          ? <circle key={i} className="ch-dot" cx={x(s[0].ts)} cy={y(s[0].score)} r="3.5" />
          : <polyline key={i} className="ch-line" points={s.map((p) => `${x(p.ts)},${y(p.score)}`).join(" ")} />)}
        <text className="ch-lab" x={L} y={H - 6}>{fmt(points[0].ts)}</text>
        <text className="ch-lab" x={W - R} y={H - 6} textAnchor="end">{fmt(points.at(-1).ts)}</text>
        {hov && <g><line className="ch-hover" x1={x(hov.ts)} x2={x(hov.ts)} y1={T} y2={H - B} /><circle className={`ch-pt ${hov.band}`} cx={x(hov.ts)} cy={y(hov.score)} r="6" /></g>}
      </svg>
      {hov && (
        <div className="tip" style={{ left: `${Math.min(88, Math.max(12, (x(hov.ts) / W) * 100))}%` }}>
          <b>{Math.round(hov.score)}</b> {WORD[hov.band] || hov.band} &middot; {new Date(hov.ts).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })}
        </div>
      )}
      <div className="legend small muted">
        <span style={{ "--c": "var(--good)" }}>Healthy (70+)</span><span style={{ "--c": "var(--watch)" }}>Check soon (40-69)</span><span style={{ "--c": "var(--crit)" }}>Needs attention (under 40)</span>
      </div>
    </div>
  );
}