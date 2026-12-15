import { useState } from "react";
import { api, login } from "../api.js";
import { Hex } from "../ui.jsx";

export default function Login({ onDone }) {
  const [email, setEmail] = useState("manager@nectardemo.com");
  const [password, setPassword] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e) {
    e.preventDefault();
    setBusy(true); setErr("");
    try { await login(email, password); onDone(await api("/auth/me")); }
    catch (x) { setErr(x.message); }
    finally { setBusy(false); }
  }
  return (
    <div className="login-wrap">
      <div className="login-art">
        <Hex size={54} tone="brand" />
        <h1>Health that does not trust its sensors.</h1>
        <p>Nectar Pulse scores every pump, chiller and air handler, and says so plainly when it cannot.</p>
        <svg className="combs" width="420" height="420" viewBox="0 0 420 420" aria-hidden="true">
          {[0, 1, 2, 3].flatMap((r) => [0, 1, 2, 3].map((c) => (
            <polygon key={`${r}${c}`} transform={`translate(${c * 104 + (r % 2) * 52},${r * 90})`} points="50,0 100,28.87 100,86.6 50,115.47 0,86.6 0,28.87" fill="none" stroke="#e0a21a" strokeWidth="3" />
          )))}
        </svg>
      </div>
      <div className="login-form">
        <form onSubmit={submit}>
          <h2>Sign in</h2>
          <label>Email<input value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="username" /></label>
          <label>Password<input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" autoFocus /></label>
          {err && <div className="error" role="alert">{err}</div>}
          <button disabled={busy || !password}>{busy ? "Signing in..." : "Sign in"}</button>
        </form>
      </div>
    </div>
  );
}