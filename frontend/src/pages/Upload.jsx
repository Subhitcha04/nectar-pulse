import { useRef, useState } from "react";
import { api } from "../api.js";
import { Empty } from "../ui.jsx";

const MAX_MB = 50;           // the API refuses bigger files with 413; checking here saves the upload

const REASONS = {            // plain-language names for the API's reject reasons; unknown codes are shown as they come
  MALFORMED_ROW: "Row is incomplete",
  UNKNOWN_ASSET: "Equipment not found (or not in your buildings)",
  UNKNOWN_TAG: "Sensor name not recognised",
  METRIC_NOT_FOR_ASSET_TYPE: "Reading does not belong to this kind of equipment",
  BAD_TIMESTAMP: "Time could not be read",
  FUTURE_TIMESTAMP: "Time is in the future",
  TOO_OLD: "Reading is older than 14 days",
  NON_NUMERIC: "Value is not a number",
  UNIT_MISMATCH: "Unit does not match the sensor",
};

export default function Upload() {
  const input = useRef(null);
  const [file, setFile] = useState(null);
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState(null);
  const [err, setErr] = useState("");

  function pick(f) {
    setRes(null); setErr("");
    if (!f) return setFile(null);
    if (!/\.csv$/i.test(f.name)) { setFile(null); return setErr("Please choose a .csv file."); }
    if (f.size > MAX_MB * 1024 * 1024) { setFile(null); return setErr(`That file is larger than ${MAX_MB} MB. Split it into smaller files.`); }
    if (f.size === 0) { setFile(null); return setErr("That file is empty."); }
    setFile(f);
  }

  async function send() {
    setBusy(true); setErr(""); setRes(null);
    try {
      setRes(await api("/ingest/csv", { method: "POST", file }));
      setFile(null); if (input.current) input.current.value = "";
    } catch (e) { setErr(e.message); }
    finally { setBusy(false); }
  }

  return (
    <>
      <div className="page-head">
        <div>
          <h2>Upload data</h2>
          <p className="muted small">Send sensor readings from a CSV file. Columns: <code>asset_ref, raw_tag, ts, value</code> (required), <code>vendor, unit</code> (optional). Bad rows are set aside with a reason; they never stop the good ones.</p>
        </div>
      </div>

      <div className="card">
        <div className="card-head"><h3>Choose a file</h3></div>
        <input ref={input} type="file" accept=".csv,text/csv" onChange={(e) => pick(e.target.files?.[0])} aria-label="CSV file" />
        {file && <p className="small muted">{file.name} ({(file.size / 1024).toFixed(1)} KB)</p>}
        <div style={{ marginTop: 12 }}>
          <button disabled={!file || busy} onClick={send}>{busy ? "Uploading..." : "Upload readings"}</button>
        </div>
        {err && <p className="error" role="alert">{err}</p>}
      </div>

      {!res && !err && !busy && <div className="card"><Empty title="Nothing uploaded yet" hint="Results appear here after you upload a file." /></div>}

      {res && (
        <div className="card" role="status">
          <div className="card-head"><h3>Upload #{res.batch_id}</h3></div>
          <p><b>{res.accepted}</b> readings accepted{res.rejected ? <>, <b>{res.rejected}</b> set aside</> : ""}{res.unit_overrides ? <>, {res.unit_overrides} converted from another unit</> : ""}.</p>
          {res.rejected > 0 && (
            <>
              <p className="small muted">Why rows were set aside:</p>
              <ul>{Object.entries(res.reasons || {}).map(([k, n]) => <li key={k}>{REASONS[k] || k}: {n}</li>)}</ul>
              {res.errors?.length > 0 && (
                <details><summary className="small">First {res.errors.length} problem rows</summary>
                  <ul className="small">{res.errors.map((e, i) => <li key={i}>Line {e.line ?? "?"}: {REASONS[e.reason] || e.reason}{e.detail ? ` (${e.detail})` : ""}</li>)}</ul>
                </details>
              )}
            </>
          )}
        </div>
      )}
    </>
  );
}
