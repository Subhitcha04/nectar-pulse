import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "../api.js";
import { STATE_LABEL, TYPE_WORD, plainAgo, fmtTime, sure } from "../util.js";
import { Empty, ErrorBox, Pill, Skeleton, useFetch } from "../ui.jsx";

const BANDS = ["critical", "watch", "good", "unknown"];
const BAND_WORD = { critical: "Needs attention", watch: "Check soon", good: "Running fine", unknown: "Not rated" };

export default function Portfolio() {
  const [sp, setSp] = useSearchParams();
  const band = sp.get("band") || "";
  const [b, setB] = useState("");
  const bld = useFetch(() => api("/buildings").catch(() => []), []);
  const sum = useFetch(() => api(`/health/summary${b ? `?building_id=${b}` : ""}`), [b]);
  const setBand = (k) => setSp(k ? { band: k } : {});

  const data = sum.data;
  const rows = (data?.assets || []).filter((a) => !band || a.band === band);

  return (
    <>
      <div className="page-head">
        <div><h2>Equipment</h2><p className="muted small">Everything we watch, with the ones that need you first. Tap a name for details.</p></div>
        <span className="grow" />
        <label className="inline">Place
        <select aria-label="Choose building" value={b} onChange={(e) => setB(e.target.value)}>
          <option value="">Everywhere</option>
          {(bld.data || []).map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
        </select></label>
      </div>
      {sum.err && !data && <ErrorBox msg={sum.err} onRetry={sum.reload} />}
      {!data && !sum.err && <div className="card"><Skeleton lines={5} h={28} /></div>}
      {data && (
        <>
          <div className="bands" role="group" aria-label="Filter by band">
            {BANDS.map((k) => (
              <button key={k} className={`band-btn ${band === k ? "on" : ""}`} onClick={() => setBand(band === k ? "" : k)}>
                {BAND_WORD[k]}<b>{data.counts[k] ?? 0}</b>
              </button>
            ))}
          </div>
          {!rows.length ? <div className="card"><Empty title="Nothing matches" hint="Clear the filter to see everything.">{band && <button className="ghost" onClick={() => setBand("")}>Clear filter</button>}</Empty></div> : (
            <table className="stack">
              <thead><tr><th>Equipment</th><th>Kind</th><th>Place</th><th>Health</th><th>Status</th><th>How sure</th><th>Checked</th></tr></thead>
              <tbody>
                {rows.map((a) => (
                  <tr key={a.asset_id}>
                    <td data-l="Name"><span><Link to={`/assets/${a.asset_id}`}>{a.name}</Link><div className="muted small">{a.asset_ref}</div></span></td>
                    <td data-l="Kind">{TYPE_WORD[a.asset_type] || a.asset_type}</td>
                    <td data-l="Place">{a.building_id}</td>
                    <td data-l="Health">{a.score == null ? <span className="muted">-</span> : <ScoreBar v={a.score} band={a.band} />}</td>
                    <td data-l="Status"><Pill kind={a.band}>{STATE_LABEL[a.state] || undefined}</Pill></td>
                    <td data-l="How sure">{a.state === "scored" ? sure(a.confidence) : <span className="muted">-</span>}</td>
                    <td data-l="Checked" title={fmtTime(a.ts)}>{plainAgo(a.ts)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <p className="muted small">
            On standby means the equipment is not running, so there is nothing to rate. If readings stop coming in, a problem is reported on the Problems page.
          </p>
        </>
      )}
    </>
  );
}

function ScoreBar({ v, band }) {
  return <div className="bar" role="img" aria-label={`Score ${Math.round(v)}`}><div className={`fill ${band}`} style={{ width: `${Math.max(6, v)}%` }} /><span>{Math.round(v)}</span></div>;
}