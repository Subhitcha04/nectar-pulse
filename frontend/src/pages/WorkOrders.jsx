import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api.js";
import { WORD, fmtTime } from "../util.js";
import { Empty, ErrorBox, Pill, Skeleton, confirmIt } from "../ui.jsx";

const CODES = [["fixed", "I fixed it"], ["false_alarm", "Nothing was wrong"], ["sensor_fault", "The sensor was faulty"], ["not_reproduced", "I could not find the problem"]];

export default function WorkOrders({ me }) {
  const [view, setView] = useState(me.role === "technician" ? "mine" : "active");
  const [rows, setRows] = useState(null);
  const [note, setNote] = useState("");
  const [err, setErr] = useState("");

  const load = useCallback(() => {
    const q = view === "mine" ? "mine=true&state=active" : view === "closed" ? "state=closed" : "state=active";
    api(`/work-orders?${q}&limit=200`).then((r) => { setRows(r); setErr(""); }).catch((e) => setErr(e.message));
  }, [view]);
  useEffect(() => { setRows(null); load(); }, [load]);

  // E21: someone else changed it first. Say so, reload, let the user decide again - never silently overwrite.
  const onConflict = (e) => { setNote(`Someone else just changed this job (it is now "${WORD[e.details.current_state] || e.details.current_state}"). We reloaded it. Please check and try again.`); load(); };

  return (
    <>
      <div className="page-head"><div><h2>Jobs</h2><p className="muted small">Repair jobs. Give a job to someone, start it, and finish it when done. If someone else changes a job first, we tell you.</p></div><span className="grow" />
        <select value={view} onChange={(e) => setView(e.target.value)}>
          <option value="active">Still open</option><option value="mine">My jobs</option><option value="closed">Finished</option>
        </select></div>
      {note && <div className="banner" onClick={() => setNote("")}>{note}</div>}
      {err && !rows && <ErrorBox msg={err} onRetry={load} />}
      {!rows && !err ? <div className="card"><Skeleton lines={4} h={30} /></div> : !rows ? null : !rows.length ? <div className="card"><Empty title="Nothing here" hint="Repair jobs are created from the Problems page." /></div> :
        rows.map((w) => <Order key={w.id} w={w} me={me} reload={load} onConflict={onConflict} />)}
    </>
  );
}

function Order({ w, me, reload, onConflict }) {
  const [open, setOpen] = useState(false);
  const [det, setDet] = useState(null);
  const [staff, setStaff] = useState([]);
  const [who, setWho] = useState("");
  const [code, setCode] = useState("fixed");
  const [notes, setNotes] = useState("");
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const manager = ["admin", "manager"].includes(me.role);
  const mine = w.assignee_id === me.id;

  useEffect(() => {
    if (!open) return;
    api(`/work-orders/${w.id}`).then(setDet).catch(() => {});
    if (manager && w.state !== "closed") api(`/staff?building_id=${w.building_id}`).then((s) => { setStaff(s); setWho((x) => x || s[0]?.id || ""); }).catch(() => {});
  }, [open, w.id, w.version, manager, w.state, w.building_id]);

  async function act(action, body) {
    setBusy(true); setMsg("");
    try { await api(`/work-orders/${w.id}/${action}`, { method: "POST", body: { ...body, version: w.version } }); reload(); }
    catch (e) { e.code === "VERSION_CONFLICT" ? onConflict(e) : setMsg(e.message); }
    finally { setBusy(false); }
  }

  return (
    <div className="card wo">
      <div className="row" onClick={() => setOpen(!open)}>
        <Pill kind={w.priority} />
        <Pill kind={w.state}>{w.state === "open" ? "Not assigned" : undefined}</Pill>
        <Link to={`/assets/${w.asset_id}`} onClick={(e) => e.stopPropagation()}><b>{w.asset_ref}</b></Link>
        <span className="title">{w.title}</span>
        <span className="muted small">{w.assignee_name ? `Given to ${w.assignee_name}` : "Nobody yet"} &middot; #{w.id}</span>
      </div>
      {open && (
        <div className="detail">
          <p className="muted small">Bring: {(w.recommended_tools || []).join(", ") || "-"}. Who should do it: {(w.recommended_skills || []).join(", ") || "-"}.</p>
          {w.state === "closed" && <p>Finished: <b>{(CODES.find((c) => c[0] === w.closure_code) || [])[1] || w.closure_code}</b> {fmtTime(w.closed_at)}{w.closure_notes ? ` - ${w.closure_notes}` : ""}</p>}
          {w.state !== "closed" && (
            <div className="actions">
              {manager && <>
                <select value={who} onChange={(e) => setWho(+e.target.value)}>{staff.map((s) => <option key={s.id} value={s.id}>{s.full_name} ({s.role})</option>)}</select>
                <button disabled={busy || !who} onClick={() => act("assign", { assignee_id: who })}>{w.assignee_id ? "Give to someone else" : "Give job to this person"}</button>
              </>}
              {w.state === "assigned" && (manager || mine) && <button disabled={busy} onClick={() => act("start", {})}>Start the job</button>}
            </div>
          )}
          {w.state !== "closed" && (manager || mine) && (
            <div style={{ marginTop: 10 }}>
              <div className="actions">
                <select value={code} onChange={(e) => setCode(e.target.value)}>{CODES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select>
                <button className="ghost" disabled={busy} onClick={() => confirmIt("Finish this job? You cannot reopen it.") && act("close", { closure_code: code, closure_notes: notes })}>Finish the job</button>
              </div>
              <textarea rows="2" placeholder="Write what you did (at least 10 letters if you fixed it)" value={notes} onChange={(e) => setNotes(e.target.value)} />
            </div>
          )}
          {msg && <div className="error">{msg}</div>}
          {det && <ul className="tl">{det.events.map((e, i) => <li key={i}>{fmtTime(e.ts)} &middot; {e.action}</li>)}</ul>}
        </div>
      )}
    </div>
  );
}