import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api.js";
import { TYPE_WORD, inWords, plainAgo, plainMsg, risk } from "../util.js";
import { Empty, ErrorBox, Hex, Pill, Skeleton, useFetch } from "../ui.jsx";
import Chart from "./Chart.jsx";

const LANES = [["critical", "Needs attention now", "Look at these first"], ["watch", "Check soon", "Not urgent, but getting worse"], ["good", "Running fine", "Nothing to do"]];
const SHOW = 8;
const nice = (a) => `${a.name}`;

export default function Dashboard({ me }) {
  const [b, setB] = useState("");
  const [pick, setPick] = useState(null);
  const [hours, setHours] = useState(168);
  const [more, setMore] = useState({});
  const tech = me.role === "technician";

  const bld = useFetch(() => api("/buildings").catch(() => []), []);
  const sum = useFetch(() => api(`/health/summary${b ? `?building_id=${b}` : ""}`), [b]);
  const wos = useFetch(() => api("/work-orders?state=active&limit=200").then((r) => r.filter((w) => !b || String(w.building_id) === String(b))), [b]);
  const mine = useFetch(() => (tech ? api("/work-orders?mine=true&state=active&limit=20") : Promise.resolve([])), [tech]);
  const alr = useFetch(() => api(`/alerts?state=active&limit=50${b ? `&building_id=${b}` : ""}`), [b]);

  const assets = sum.data?.assets || [];
  const by = (k) => assets.filter((a) => a.band === k);
  const unscored = assets.filter((a) => a.band === "unknown");

  useEffect(() => { setPick(null); }, [b]);
  const worst = assets.find((a) => a.score != null);
  const selId = pick ?? worst?.asset_id ?? null;
  const sel = assets.find((a) => a.asset_id === selId);
  const hist = useFetch(() => (selId ? api(`/assets/${selId}/health/history?hours=${hours}`) : Promise.resolve([])), [selId, hours]);

  const upcoming = useMemo(() => assets
    .filter((a) => a.state === "scored" && a.p_fail != null && (a.p_fail >= 0.2 || a.band === "critical"))
    .sort((x, y) => y.p_fail - x.p_fail), [assets]);

  const newest = assets.reduce((m, a) => (a.ts > m ? a.ts : m), "");
  const first = by("critical")[0] || by("watch")[0];
  const urgentCount = by("critical").length;

  return (
    <>
      <div className="page-head">
        <div>
          <h2>Home</h2>
          <p className="muted small">{newest ? `Checked ${plainAgo(newest)}` : "This page updates by itself as new readings arrive."}</p>
        </div>
        <span className="grow" />
        <label className="inline">Place
          <select aria-label="Choose building" value={b} onChange={(e) => setB(e.target.value)}>
            <option value="">Everywhere</option>
            {(bld.data || []).map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
          </select>
        </label>
      </div>

      {sum.err && !sum.data && <ErrorBox msg={sum.err} onRetry={sum.reload} />}
      {sum.loading && !sum.data && <div className="card"><Skeleton h={60} lines={2} /></div>}

      {sum.data && !assets.length && <div className="card"><Empty title="No equipment to show" hint="Try another place, or ask your supervisor to check that readings are coming in." /></div>}

      {sum.data && !!assets.length && (
        <section className={`start ${first ? first.band : "good"}`} aria-label="Start here">
          <Hex size={64} tone={first ? first.band : "good"}>{first ? "!" : "ok"}</Hex>
          <div className="grow">
            <div className="start-k">START HERE</div>
            {first ? (
              <>
                <h3>{first.name} {first.band === "critical" ? "needs attention now" : "needs a check soon"}</h3>
                <p>
                  {first.p_fail != null && first.p_fail >= 0.2
                    ? <>{risk(first.p_fail)} to stop working{first.rul_hours ? ` ${inWords(first.rul_hours)}` : " soon"}. </>
                    : <>Its health is getting worse. </>}
                  {urgentCount > 1 ? `${urgentCount - 1} other item${urgentCount > 2 ? "s" : ""} also need${urgentCount > 2 ? "" : "s"} attention.` : ""}
                </p>
              </>
            ) : (
              <>
                <h3>All good right now</h3>
                <p>Nothing needs your attention. You can check back later.</p>
              </>
            )}
          </div>
          {first && <Link className="btn" to={`/assets/${first.asset_id}`}>See what to check</Link>}
        </section>
      )}

      {tech && (
        <section className="card" aria-label="My jobs">
          <div className="card-head"><h3>Your jobs</h3><Link to="/work-orders" className="small">See all jobs</Link></div>
          {mine.loading && !mine.data ? <Skeleton lines={2} h={34} /> : mine.err ? <ErrorBox msg={mine.err} onRetry={mine.reload} /> :
            !mine.data?.length ? <Empty title="No jobs for you right now" hint="When a job is given to you it will appear here." /> : (
              <ul className="list big">
                {mine.data.map((w) => (
                  <li key={w.id}>
                    <Pill kind={w.priority} />
                    <div className="grow"><Link to="/work-orders" className="t">{w.title}</Link><span className="sub">{w.asset_ref}</span></div>
                    <Pill kind={w.state} />
                  </li>
                ))}
              </ul>
            )}
        </section>
      )}

      {sum.data && !!assets.length && (
        <>
          <h3 className="sec">All equipment</h3>
          <section className="lanes" aria-label="Equipment by health">
            {LANES.map(([k, label, hint]) => {
              const list = by(k), open = more[k], shown = open ? list : list.slice(0, SHOW);
              return (
                <div key={k} className={`lane ${k}`}>
                  <div className="lane-head">
                    <Hex size={50} tone={k}>{list.length}</Hex>
                    <div><h3>{label}</h3><span className="muted">{hint}</span></div>
                  </div>
                  {!list.length ? <div className="muted chips">None</div> : (
                    <div className="chips">
                      {shown.map((a) => (
                        <button key={a.asset_id} className={`achip ${k} ${a.asset_id === selId ? "on" : ""}`} onClick={() => setPick(a.asset_id)}>
                          <b>{Math.round(a.score)}</b>{nice(a)}
                        </button>
                      ))}
                      {list.length > SHOW && <button className="ghost lane-more" onClick={() => setMore({ ...more, [k]: !open })}>{open ? "Show fewer" : `Show ${list.length - SHOW} more`}</button>}
                    </div>
                  )}
                </div>
              );
            })}
          </section>
          {!!unscored.length && (
            <p className="muted notscored">
              Not rated right now: {unscored.map((a) => a.name).join(", ")}. This is normal for equipment on standby.
            </p>
          )}
          <p className="muted small hintline">Tap any item above to see how it has been doing. The number is its health out of 100. Higher is better.</p>

          <div className="cols">
            <section className="card" aria-label="Health over time">
              <div className="card-head">
                <h3>{sel ? `How ${sel.name} has been doing` : "How it has been doing"}</h3>
                <select aria-label="Choose equipment" value={selId ?? ""} onChange={(e) => setPick(+e.target.value)}>
                  {assets.map((a) => <option key={a.asset_id} value={a.asset_id}>{a.name}</option>)}
                </select>
                <select aria-label="How far back" value={hours} onChange={(e) => setHours(+e.target.value)}>
                  <option value="72">Last 3 days</option><option value="168">Last 7 days</option><option value="336">Last 14 days</option>
                </select>
              </div>
              {hist.err ? <ErrorBox msg={hist.err} onRetry={hist.reload} /> : hist.loading && !hist.data ? <Skeleton h={200} /> : <Chart points={hist.data || []} />}
              {sel && <p><Link to={`/assets/${sel.asset_id}`}>Open {sel.name}</Link></p>}
            </section>

            <section className="card" aria-label="Likely to break soon">
              <div className="card-head"><h3>Likely to stop working soon</h3></div>
              {!upcoming.length ? <Empty title="Nothing expected to stop working" hint="No equipment looks likely to fail in the next 3 days." /> : (
                <ul className="list big">
                  {upcoming.map((a) => (
                    <li key={a.asset_id}>
                      <div className="grow">
                        <Link to={`/assets/${a.asset_id}`} className="t">{a.name}</Link>
                        <span className="sub">{TYPE_WORD[a.asset_type] || a.asset_type} &middot; {a.rul_hours ? `may stop working ${inWords(a.rul_hours)}` : "time not known"}</span>
                        <div className="meter" aria-hidden="true"><i style={{ width: `${Math.round(a.p_fail * 100)}%` }} /></div>
                      </div>
                      <div className="pf"><b>{risk(a.p_fail)}</b></div>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </div>
        </>
      )}

      <div className="cols even">
        <section className="card" aria-label="Open jobs">
          <div className="card-head"><h3>Repair jobs in progress</h3><Link to="/work-orders" className="small">See all</Link></div>
          {wos.err ? <ErrorBox msg={wos.err} onRetry={wos.reload} /> : wos.loading && !wos.data ? <Skeleton lines={3} h={34} /> :
            !wos.data?.length ? <Empty title="No open jobs" hint="When someone creates a repair job it shows up here." /> : (
              <ul className="list big">
                {wos.data.slice(0, 6).map((w) => (
                  <li key={w.id}>
                    <Pill kind={w.priority} />
                    <div className="grow"><Link to="/work-orders" className="t">{w.title}</Link><span className="sub">{w.assignee_name ? `Given to ${w.assignee_name}` : "Nobody has taken it yet"}</span></div>
                    <Pill kind={w.state}>{w.state === "open" ? "Not assigned" : undefined}</Pill>
                  </li>
                ))}
                {wos.data.length > 6 && <li className="muted small">and {wos.data.length - 6} more</li>}
              </ul>
            )}
        </section>

        <section className="card" aria-label="Problems">
          <div className="card-head"><h3>Problems reported</h3><Link to="/alerts" className="small">See all</Link></div>
          {alr.err ? <ErrorBox msg={alr.err} onRetry={alr.reload} /> : alr.loading && !alr.data ? <Skeleton lines={3} h={34} /> :
            !alr.data?.length ? <Empty title="No problems" hint="Nothing is reported right now." /> : (
              <ul className="list big">
                {alr.data.slice(0, 6).map((a) => (
                  <li key={a.id}>
                    <Pill kind={a.severity} />
                    <div className="grow"><Link to="/alerts" className="t">{a.asset_ref}</Link><span className="sub">{plainMsg(a.message)}</span></div>
                    <span className="muted small">{plainAgo(a.last_seen)}</span>
                  </li>
                ))}
                {alr.data.length > 6 && <li className="muted small">and {alr.data.length - 6} more</li>}
              </ul>
            )}
        </section>
      </div>

      <details className="card help">
        <summary>How to read this page</summary>
        <ul>
          <li><b>Start here</b> tells you what to look at first.</li>
          <li>Each piece of equipment has a <b>health number from 0 to 100</b>. Higher is better.</li>
          <li><b>Needs attention now</b> means a problem is likely. <b>Check soon</b> means it is slipping. <b>Running fine</b> means leave it.</li>
          <li>Tap any name to see more. Nothing you tap on this page changes anything.</li>
        </ul>
      </details>
    </>
  );
}