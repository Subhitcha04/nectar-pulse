"""S9: explain an alert in plain English + recommend skills/tools.  LLM = Gemini free tier; a deterministic template is the fallback.

GUARANTEES (what makes this safe to demo):
  * The template always works: no key, no network, rate limit, bad JSON, timeout, or a guard failure all end in the template.
  * The LLM may only describe EVIDENCE WE GIVE IT (SHAP/rule factors + score numbers). It must return `evidence_used`;
    any metric it cites that is not in the evidence rejects the whole answer (no invented causes).
  * Numbers (score, p_fail, RUL) are never taken from the LLM: they are stamped into the result by us.
  * Cached per (alert, evidence) for 6 h and limited to 10 calls/min (free tier is ~15/min) so a page refresh never burns quota.
"""
import hashlib
import json
import logging
import os

import httpx
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import text

from app.core.redis_client import redis_client
from app.workorders import rules as WR

log = logging.getLogger("llm")
MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.0-flash")
URL = "https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
TIMEOUT_S = float(os.environ.get("LLM_TIMEOUT_S", "8"))
RPM = int(os.environ.get("LLM_RPM", "10"))
CACHE_TTL = 6 * 3600

# metric keyword -> (likely cause, actions).  Used by the template and as the grounding vocabulary.
KNOWLEDGE = {
    "vibration": ("mechanical wear or misalignment (bearing, coupling, cavitation)", ["check shaft alignment and coupling", "inspect bearings for wear or lubrication loss", "listen for cavitation at the pump inlet"]),
    "temp": ("cooling or heat-transfer degradation", ["inspect heat exchanger and filters for fouling", "check refrigerant charge and flow", "verify temperature sensor calibration"]),
    "current": ("rising electrical load (friction, motor winding, or blockage)", ["measure phase currents and compare with nameplate", "inspect motor and drive for overheating"]),
    "power": ("abnormal energy draw for the load", ["compare power against load over the last day", "check for mechanical drag or a failing drive"]),
    "pressure": ("restricted flow or leakage", ["check filters and strainers for clogging", "inspect pipework and seals for leaks"]),
    "flow": ("restricted flow or leakage", ["check valves and strainers", "inspect for leaks"]),
    "fuel": ("low fuel level", ["refuel and record the delivery", "check the level sensor"]),
    "runtime": ("runtime counter anomaly", ["verify the runtime counter and gateway time sync"]),
}
GENERIC = ("multi-metric drift from normal behaviour", ["run a full inspection against the maintenance checklist", "compare current readings with the asset's baseline"])


class Explanation(BaseModel):
    summary: str = Field(max_length=400)
    likely_cause: str = Field(max_length=300)
    actions: list[str] = Field(min_length=1, max_length=5)
    skills: list[str] = Field(default_factory=list, max_length=5)
    tools: list[str] = Field(default_factory=list, max_length=6)
    evidence_used: list[str] = Field(default_factory=list)
    source: str = "template"
    facts: dict = {}


async def build_evidence(session, alert_id: int) -> dict | None:
    a = (await session.execute(text(
        "SELECT a.id, a.asset_id, a.kind, a.severity, a.message, a.incident_id, s.asset_ref, s.asset_type, s.criticality "
        "FROM alerts a JOIN assets s ON s.id = a.asset_id WHERE a.id = :i"), {"i": alert_id})).mappings().first()
    if a is None:
        return None
    h = (await session.execute(text("SELECT ts, state, band, score, p_fail, rul_hours, top_factors FROM health_snapshots "
                                    "WHERE asset_id = :a AND state = 'scored' ORDER BY ts DESC LIMIT 1"), {"a": a["asset_id"]})).mappings().first()
    tf = {}
    if h and h["top_factors"]:
        tf = h["top_factors"] if isinstance(h["top_factors"], dict) else json.loads(h["top_factors"])
    factors = [f.get("factor") for f in (tf.get("factors") or []) if f.get("factor")]
    cascade = []
    if a["incident_id"]:
        cascade = list((await session.execute(text(
            "SELECT s.asset_ref FROM alerts x JOIN assets s ON s.id = x.asset_id WHERE x.incident_id = :i AND x.id <> :a"),
            {"i": a["incident_id"], "a": alert_id})).scalars().all())
    return {"alert": dict(a), "factors": factors, "notes": tf.get("notes") or [], "cascade_with": cascade,
            "facts": {"score": h and h["score"], "p_fail": h and h["p_fail"], "rul_hours": h and h["rul_hours"], "band": h and h["band"]}}


def _cause_for(factors: list[str], kind: str):
    for f in factors:
        for key, v in KNOWLEDGE.items():
            if key in f.lower():
                return v
    if kind == "fuel":
        return KNOWLEDGE["fuel"]
    return GENERIC


def template(ev: dict) -> Explanation:
    a, f = ev["alert"], ev["facts"]
    cause, actions = _cause_for(ev["factors"], a["kind"])
    skills, tools = WR.defaults_for(a["asset_type"])
    bits = [a["message"].rstrip(". ") + "."]
    if ev["cascade_with"]:
        bits.append(f"Related alerts on {', '.join(ev['cascade_with'][:3])}: the fault may be propagating downstream.")
    if f.get("rul_hours") and "to failure" not in a["message"]:
        bits.append(f"Estimated {f['rul_hours']:.0f} h to failure.")
    return Explanation(summary=" ".join(bits)[:400], likely_cause=cause, actions=actions[:4], skills=skills, tools=tools,
                       evidence_used=list(dict.fromkeys(ev["factors"])), source="template", facts=f)


def guard(exp: Explanation, ev: dict) -> bool:
    """Reject answers that cite evidence we did not provide."""
    allowed = {x.lower() for x in ev["factors"]}
    return all(c.lower() in allowed for c in exp.evidence_used)


PROMPT = """You are a maintenance assistant for a building-asset platform. Using ONLY the evidence below, explain the alert to a
facility manager. Do not invent measurements or causes that the evidence does not support. Reply with JSON only:
{{"summary": str (<=2 sentences), "likely_cause": str, "actions": [str] (1-4 concrete checks), "skills": [str], "tools": [str],
  "evidence_used": [str]}}   // evidence_used must be a subset of the metric names listed under factors
EVIDENCE:
asset: {ref} ({atype}, criticality {crit})
alert: {kind}/{sev}: {msg}
factors (most influential first): {factors}
model notes: {notes}
health: score {score}, failure probability 72h {p}, remaining useful life hours {rul}
also alerting: {cascade}
"""


async def _rate_ok() -> bool:
    import time
    key = f"llm:rpm:{int(time.time() // 60)}"
    n = await redis_client.incr(key)
    if n == 1:
        await redis_client.expire(key, 90)
    return n <= RPM


async def call_gemini(ev: dict, client: httpx.AsyncClient | None = None) -> Explanation | None:
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key:
        return None
    a, f = ev["alert"], ev["facts"]
    prompt = PROMPT.format(ref=a["asset_ref"], atype=a["asset_type"], crit=a["criticality"], kind=a["kind"], sev=a["severity"], msg=a["message"],
                           factors=ev["factors"] or "none", notes=ev["notes"] or "none", score=f.get("score"), p=f.get("p_fail"),
                           rul=f.get("rul_hours"), cascade=ev["cascade_with"] or "none")
    body = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json", "maxOutputTokens": 500}}
    own = client is None
    client = client or httpx.AsyncClient(timeout=TIMEOUT_S)
    try:
        r = await client.post(URL.format(m=MODEL), headers={"x-goog-api-key": key}, json=body)   # header, not ?key=: httpx errors echo the URL into logs
        r.raise_for_status()
        raw = r.json()["candidates"][0]["content"]["parts"][0]["text"]
        exp = Explanation(**json.loads(raw))
    except (httpx.HTTPError, KeyError, IndexError, ValueError, ValidationError) as e:
        log.warning("gemini failed (%s): %s", type(e).__name__, str(e)[:120])
        return None
    finally:
        if own:
            await client.aclose()
    exp.source, exp.facts = "llm", f                      # numbers come from us, not from the model
    return exp if guard(exp, ev) else None


async def explain(ev: dict, client: httpx.AsyncClient | None = None, use_llm: bool = True) -> Explanation:
    ck = "llm:explain:" + hashlib.sha1(json.dumps([ev["alert"]["id"], ev["alert"]["message"], ev["factors"], ev["cascade_with"]], default=str).encode()).hexdigest()
    if use_llm:
        cached = await redis_client.get(ck)
        if cached:
            return Explanation(**json.loads(cached))
        if os.environ.get("GEMINI_API_KEY") and await _rate_ok():
            exp = await call_gemini(ev, client)
            if exp:
                await redis_client.set(ck, exp.model_dump_json(), ex=CACHE_TTL)
                return exp
    return template(ev)