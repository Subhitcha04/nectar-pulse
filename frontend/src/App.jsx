import { useEffect, useState } from "react";
import { NavLink, Navigate, Route, Routes } from "react-router-dom";
import { api, tokens } from "./api.js";
import { Hex, Skeleton } from "./ui.jsx";
import Login from "./pages/Login.jsx";
import Dashboard from "./pages/Dashboard.jsx";
import Portfolio from "./pages/Portfolio.jsx";
import Alerts from "./pages/Alerts.jsx";
import Asset from "./pages/Asset.jsx";
import WorkOrders from "./pages/WorkOrders.jsx";
import Upload from "./pages/Upload.jsx";

const Ico = ({ d }) => <svg viewBox="0 0 24 24" aria-hidden="true"><path d={d} /></svg>;
const NAV = [
  ["/", "Home", "M3 12l9-8 9 8M5 10v10h14V10", true],
  ["/assets", "Equipment", "M4 6h16M4 12h16M4 18h16", false],
  ["/alerts", "Problems", "M12 3l10 18H2L12 3zM12 10v5M12 18v.5", false],
  ["/work-orders", "Jobs", "M9 4h6v3H9zM6 6H5v15h14V6h-1M9 13l2 2 4-4", false],
  ["/upload", "Upload data", "M12 16V4M7 9l5-5 5 5M4 20h16", false, ["admin", "manager"]],   // last item: roles that may see it
];

export default function App() {
  const [me, setMe] = useState(null);
  const [ready, setReady] = useState(false);

  useEffect(() => {
    const out = () => { tokens.clear(); setMe(null); };
    window.addEventListener("np-logout", out);
    if (tokens.get()) api("/auth/me").then(setMe).catch(() => {}).finally(() => setReady(true));
    else setReady(true);
    return () => window.removeEventListener("np-logout", out);
  }, []);

  if (!ready) return <div className="center"><div style={{ width: 220 }}><Skeleton lines={3} /></div></div>;
  if (!me) return <Login onDone={setMe} />;

  return (
    <div className="shell">
      <aside className="side">
        <div className="brand"><Hex size={30} tone="brand" /><div>Nectar Pulse<small>Asset health</small></div></div>
        <nav aria-label="Main">
          {NAV.filter(([, , , , roles]) => !roles || roles.includes(me.role)).map(([to, label, d, end]) => <NavLink key={to} to={to} end={end}><Ico d={d} />{label}</NavLink>)}
        </nav>
        <span className="grow" />
        <div className="who"><b>{me.full_name}</b><span>{me.role}</span></div>
        <button className="ghost" onClick={() => { tokens.clear(); setMe(null); }}>Sign out</button>
      </aside>
      <main>
        <Routes>
          <Route path="/" element={<Dashboard me={me} />} />
          <Route path="/assets" element={<Portfolio />} />
          <Route path="/alerts" element={<Alerts me={me} />} />
          <Route path="/assets/:id" element={<Asset me={me} />} />
          <Route path="/work-orders" element={<WorkOrders me={me} />} />
          <Route path="/upload" element={["admin", "manager"].includes(me.role) ? <Upload /> : <Navigate to="/" />} />
          <Route path="*" element={<Navigate to="/" />} />
        </Routes>
      </main>
    </div>
  );
}