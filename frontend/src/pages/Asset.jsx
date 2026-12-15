import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api } from "../api.js";
import { STATE_LABEL, fmtTime, inWords, plainAgo, plainMsg, risk, sure } from "../util.js";
import { Empty, ErrorBox, Pill, Ring, Skeleton, useFetch } from "../ui.jsx";
import Chart from "./Chart.jsx";

export default function Asset() {
  const { id } = useParams();
  const [hours, setHours] = useState(336);
  const main = useFetch(() => Promise.all([
    api(`/assets/${id}/health`), api(`/alerts?asset_id=${id}&state=active`), api(`/assets/${id}/maintenance?limit=8`),
    api("/health/summary").then((r) => r.assets.find((x) => String(x.asset_id) === String(id))).catch(() => null),
  ]), [id]);
  const hist = useFetch(() => api(`/assets/${id}/health/history?hours=${hours}`), [id, hours]);
  const firstAlert = main.data?.[1]?.[0]?.id;
  const exp = useFetch(() => (firstAlert ? api(`/alerts/${firstAlert}/explanation`) : Promise.resolve(null)), [firstAlert]);

  if (main.err && !main.data) return <><Link to="/assets">&larr; Back to equipment</Link><div style={{ marginTop: 12 }}><ErrorBox msg={main.err} onRetry={main.reload} /></div></>;
  if (!main.data) return <div className="card"><Skeleton h={90} /><Skeleton lines={4} /></div>;

  const [h, alerts, maint, info] = main.data;
  const s = h.latest;
  const shown = s?.state === "scored" ? s : h.last_scored;       // when it can't be scored now, show the last real score, dimmed and labelled
  const factors = shown?.top_factors?.factors || [];
  const notes = s?.top_factors?.notes || [];

  return (
    <>
      <div className="page-head"><div><Link to="/assets">&larr; Back to equipment</Link><h2>{info?.name || h.asset_ref}</h2>{info && <span className="muted small">{h.asset_ref}</span>}</div></div>
      {h.freshness.stale && <div className="banner">We have not received new readings for {Math.round(h.freshness.age_minutes / 60)} hours (last one {fmtTime(h.freshness.last_reading_ts)}). What you see below is the last rating we made, not live.</div>}
      {s && s.state !== "scored" && <div className="banner">{STATE_LABEL[s.state]}: we cannot rate this equipment right now.{h.last_scored && ` Showing its last rating from ${plainAgo(h.last_scored.ts)}.`}</div>}
      {exp.data && (
        <section className="card todo" aria-label="What to check">
          <div className="card-head"><h3>What to check</h3></div>
          <p>{exp.data.summary}</p>
          {!!exp.data.actions?.length && <ol className="steps">{exp.data.actions.map((x) => <li key={x}>{x}</li>)}</ol>}
          {(!!exp.data.tools?.length || !!exp.data.skills?.length) && <p className="muted small">{exp.data.tools?.length ? `Bring: ${exp.data.tools.join(", ")}. ` : ""}{exp.data.skills?.length ? `Who should do it: ${exp.data.skills.join(", ")}.` : ""}</p>}
        </section>
      )}
      <div className="card kpi" style={s?.state !== "scored" ? { opacity: 0.75 } : undefined}>
        <Ring value={shown?.score} band={shown?.band} />
        <div className="k"><span className="muted small">Status</span><Pill kind={shown?.band || "unknown"} /></div>
        <div className="k"><span className="muted small">Chance it stops working in 3 days</span><b>{shown?.p_fail == null ? "-" : risk(shown.p_fail)}</b></div>
        <div className="k"><span className="muted small">May stop working</span><b>{shown?.rul_hours ? inWords(shown.rul_hours) : "-"}</b></div>
        <div className="k"><span className="muted small">How sure we are</span><b>{shown ? sure(shown.confidence) : "-"}</b></div>
      </div>
      <div className="grid2">
        <div className="card">
          <div className="card-head"><h3>How it has been doing</h3>
            <select aria-label="Range" value={hours} onChange={(e) => setHours(+e.target.value)}><option value="72">Last 3 days</option><option value="168">Last 7 days</option><option value="336">Last 14 days</option></select></div>
          {hist.err ? <ErrorBox msg={hist.err} onRetry={hist.reload} /> : hist.loading && !hist.data ? <Skeleton h={200} /> : <Chart points={hist.data || []} />}
          <p className="muted small">Higher is better. A gap in the line means we could not rate it then (on standby, or the sensors could not be trusted).</p>
        </div>
        <div className="card">
          <div className="card-head"><h3>What we noticed</h3></div>
          {!factors.length ? <Empty title="Nothing unusual" hint="Either it is healthy, or we cannot rate it right now." /> :
            factors.map((f, i) => <div key={i} className="factor"><span>{f.factor}</span></div>)}
          {notes.map((n, i) => <p key={i} className="muted small">* {n}</p>)}
        </div>
      </div>
      <div className="grid2">
        <div className="card"><div className="card-head"><h3>Problems reported</h3></div>
          {!alerts.length ? <Empty title="No problems reported" /> : alerts.map((a) => <div key={a.id} className="factor"><span><Pill kind={a.severity} /> {plainMsg(a.message)}</span></div>)}
          <p className="small"><Link to="/alerts">See all problems</Link></p></div>
        <div className="card"><div className="card-head"><h3>Past repairs and checks</h3></div>
          {!maint.length ? <Empty title="Nothing recorded yet" /> : <ul className="tl">{maint.map((m) => <li key={m.id}>{fmtTime(m.ts)} | {m.action}</li>)}</ul>}</div>
      </div>
    </>
  );
}