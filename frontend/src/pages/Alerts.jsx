import { useCallback, useEffect, useState } from "react";
import { api } from "../api.js";
import { WORD, plainAgo, plainMsg } from "../util.js";
import { Empty, ErrorBox, Pill, Skeleton, confirmIt } from "../ui.jsx";

export default function Alerts({ me }) {
  const [state, setState] = useState("active");
  const [sev, setSev] = useState("");
  const [rows, setRows] = useState(null);
  const [err, setErr] = useState("");

  const load = useCallback(() => {
    const q = new URLSearchParams({ state, limit: "200", ...(sev ? { severity: sev } : {}) });
    api(`/alerts?${q}`).then((r) => { setRows(r); setErr(""); }).catch((e) => setErr(e.message));
  }, [state, sev]);
  useEffect(() => { setRows(null); load(); }, [load]);

  // group alerts that belong to one incident (pump -> chiller -> AHU cascade) under one heading
  const groups = {};
  (rows || []).forEach((a) => { (groups[a.incident_id ? `i${a.incident_id}` : `a${a.id}`] ??= []).push(a); });

  return (
    <>
      <div className="page-head">
        <div><h2>Problems</h2><p className="muted small">Tap a problem to see what is wrong and what to check. Problems with the same cause are grouped together.</p></div>
        <span className="grow" />
        <select value={state} onChange={(e) => setState(e.target.value)}>
          <option value="active">Still to deal with</option><option value="open">New</option>
          <option value="acknowledged">Seen</option><option value="resolved">Done</option>
        </select>
        <select value={sev} onChange={(e) => setSev(e.target.value)}>
          <option value="">Any importance</option><option value="critical">Urgent</option><option value="warning">Check soon</option><option value="info">For your info</option>
        </select>
      </div>
      {err && !rows && <ErrorBox msg={err} onRetry={load} />}
      {!rows && !err ? <div className="card"><Skeleton lines={4} h={30} /></div> : !rows ? null : !rows.length ? <div className="card"><Empty title="No alerts" hint="Nothing matches these filters." /></div> :
        Object.entries(groups).map(([k, list]) => (
          <div key={k} className={list.length > 1 ? "incident" : ""}>
            {list.length > 1 && <div className="incident-head">These {list.length} problems are connected and probably have one cause</div>}
            {list.map((a) => <AlertCard key={a.id} a={a} me={me} onChange={load} />)}
          </div>
        ))}
    </>
  );
}

function AlertCard({ a, me, onChange }) {
  const [open, setOpen] = useState(false);
  const [exp, setExp] = useState(null);
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const canResolve = ["admin", "manager"].includes(me.role);

  async function toggle() {
    setOpen(!open);
    if (!open && !exp) api(`/alerts/${a.id}/explanation`).then(setExp).catch((e) => setMsg(e.message));
  }
  async function act(path, body, okMsg) {
    setBusy(true); setMsg("");
    try { const r = await api(path, { method: "POST", body }); setMsg(okMsg?.(r) || ""); onChange(); }
    catch (e) { setMsg(e.code === "WORK_ORDER_EXISTS" ? `A repair job (#${e.details.work_order_id}) already exists for this.` : e.message); }
    finally { setBusy(false); }
  }

  return (
    <div className={`card alert ${a.severity} ${a.state}`}>
      <div className="row" onClick={toggle}>
        <Pill kind={a.severity} />
        <b>{a.asset_ref}</b>
        <span className="msg">{plainMsg(a.message)}</span>
        <span className="muted small">{WORD[a.state] || a.state} &middot; {plainAgo(a.last_seen)}</span>
      </div>
      {open && (
        <div className="detail">
          {!exp ? <Skeleton lines={3} /> : (
            <>
              <p>{exp.summary}</p>
              <p><b>Most likely cause:</b> {exp.likely_cause}</p>
              <b>What to check</b><ul>{exp.actions.map((x) => <li key={x}>{x}</li>)}</ul>
              <p className="muted small">Bring: {exp.tools.join(", ")}. Who should do it: {exp.skills.join(", ")}.</p>
            </>
          )}
          <div className="actions">
            {a.state === "open" && <button disabled={busy} onClick={() => act(`/alerts/${a.id}/acknowledge`, undefined, () => "Thanks. Marked as seen.")}>I have seen this</button>}
            {canResolve && a.state !== "resolved" && <button disabled={busy} className="ghost" onClick={() => confirmIt("Mark this problem as done? Only do this if it is really sorted out.") && act(`/alerts/${a.id}/resolve`, undefined, () => "Marked as done.")}>Mark as done</button>}
            {canResolve && a.state !== "resolved" && (
              <button disabled={busy} onClick={() => act("/work-orders", { alert_id: a.id }, (r) => `Repair job #${r.id} created (${WORD[r.priority] || r.priority}).`)}>Create a repair job</button>
            )}
            {msg && <span className="muted">{msg}</span>}
          </div>
        </div>
      )}
    </div>
  );
}