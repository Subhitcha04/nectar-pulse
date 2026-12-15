"""Alerts + incidents API. Scope: admin sees all, others only their buildings; out-of-scope = 404 (never 403, no existence leak)."""
import json
from datetime import datetime

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.deps import building_scope, get_current_user, require_role
from app.core.errors import AppError

router = APIRouter(tags=["alerts"], dependencies=[Depends(get_current_user)])

SELECT = ("SELECT a.id, a.asset_id, s.asset_ref, s.building_id, a.fingerprint, a.kind, a.state, a.severity, a.message, "
          "a.first_seen, a.last_seen, a.occurrence_count, a.incident_id FROM alerts a JOIN assets s ON s.id = a.asset_id ")


class AlertOut(BaseModel):
    id: int
    asset_id: int
    asset_ref: str
    building_id: int
    fingerprint: str
    kind: str
    state: str
    severity: str
    message: str
    first_seen: datetime
    last_seen: datetime
    occurrence_count: int
    incident_id: int | None


def _scope_sql(scope) -> tuple[str, dict]:
    return ("", {}) if scope is None else (" AND s.building_id IN :bids", {"bids": list(scope) or [-1]})


async def _fetch(session, where: str, params: dict, scope, tail: str = "") -> list:
    sc, sp = _scope_sql(scope)
    q = text(SELECT + "WHERE 1=1 " + where + sc + tail)
    for k in [k for k in ("bids", "states") if k in {**params, **sp}]:
        q = q.bindparams(bindparam(k, expanding=True))
    return (await session.execute(q, {**params, **sp})).mappings().all()


@router.get("/alerts", response_model=list[AlertOut])
async def list_alerts(state: str | None = Query(None, pattern="^(open|acknowledged|resolved|active)$"),
                      severity: str | None = Query(None, pattern="^(info|warning|critical)$"),
                      kind: str | None = None, building_id: int | None = None, asset_id: int | None = None,
                      limit: int = Query(100, ge=1, le=500), session: AsyncSession = Depends(get_session),
                      scope=Depends(building_scope)):
    where, p = "", {"lim": limit}
    if state == "active":                                      # open + acknowledged: what still needs attention
        where += " AND a.state <> 'resolved'"
    elif state:
        where, p["st"] = where + " AND a.state = :st", state
    for col, key, val in (("a.severity", "sev", severity), ("a.kind", "kind", kind),
                          ("s.building_id", "bid", building_id), ("a.asset_id", "aid", asset_id)):
        if val is not None:
            where += f" AND {col} = :{key}"
            p[key] = val
    return await _fetch(session, where, p, scope,
                        " ORDER BY FIELD(a.severity,'critical','warning','info'), a.last_seen DESC LIMIT :lim")


async def _one(session, alert_id: int, scope):
    rows = await _fetch(session, " AND a.id = :i", {"i": alert_id}, scope)
    if not rows:
        raise AppError(404, "alert_not_found", "Alert not found")
    return rows[0]


@router.get("/alerts/{alert_id}", response_model=AlertOut)
async def get_alert(alert_id: int, session: AsyncSession = Depends(get_session), scope=Depends(building_scope)):
    return await _one(session, alert_id, scope)


class Note(BaseModel):
    note: str | None = None


async def _transition(session, user, alert_id, scope, new_state: str, allowed_from: tuple, note: str | None):
    a = await _one(session, alert_id, scope)
    if a["state"] not in allowed_from:                          # stale UI / double click: say so, do not silently succeed
        raise AppError(409, "invalid_transition", f"Alert is {a['state']}; cannot move to {new_state}")
    res = await session.execute(text("UPDATE alerts SET state = :n WHERE id = :i AND state = :o"),
                                {"n": new_state, "i": alert_id, "o": a["state"]})
    if res.rowcount == 0:                                       # lost a race with another user/worker
        raise AppError(409, "invalid_transition", "Alert changed state; reload")
    await session.execute(text("INSERT INTO audit_log (actor_id, entity, entity_id, action, diff) VALUES (:u,'alert',:i,:a,:d)"),
                          {"u": user.id, "i": alert_id, "a": new_state, "d": json.dumps({"from": a["state"], "note": note})})
    await session.commit()
    return await _one(session, alert_id, scope)


@router.post("/alerts/{alert_id}/acknowledge", response_model=AlertOut)
async def acknowledge(alert_id: int, body: Note = Note(), session: AsyncSession = Depends(get_session),
                      user=Depends(require_role("admin", "manager", "technician")), scope=Depends(building_scope)):
    return await _transition(session, user, alert_id, scope, "acknowledged", ("open",), body.note)


@router.post("/alerts/{alert_id}/resolve", response_model=AlertOut)
async def resolve(alert_id: int, body: Note = Note(), session: AsyncSession = Depends(get_session),
                  user=Depends(require_role("admin", "manager")), scope=Depends(building_scope)):
    return await _transition(session, user, alert_id, scope, "resolved", ("open", "acknowledged"), body.note)


@router.get("/incidents")
async def list_incidents(active: bool = True, session: AsyncSession = Depends(get_session), scope=Depends(building_scope)):
    sc, sp = _scope_sql(scope)
    q = text("SELECT i.id, i.root_asset_id, r.asset_ref AS root_ref, i.suspected_cause, i.opened_at, COUNT(a.id) AS alerts, "
             "SUM(a.state <> 'resolved') AS active_alerts, MAX(FIELD(a.severity,'info','warning','critical')) AS sev "
             "FROM incidents i JOIN assets r ON r.id = i.root_asset_id JOIN alerts a ON a.incident_id = i.id "
             "JOIN assets s ON s.id = r.id WHERE 1=1 " + sc + " GROUP BY i.id, r.asset_ref " +
             ("HAVING active_alerts > 0 " if active else "") + "ORDER BY i.opened_at DESC LIMIT 100")
    if sp:
        q = q.bindparams(bindparam("bids", expanding=True))
    rows = (await session.execute(q, sp)).mappings().all()
    return [{**dict(r), "alerts": int(r["alerts"]), "active_alerts": int(r["active_alerts"]),
             "severity": ("info", "warning", "critical")[max(int(r["sev"]) - 1, 0)]} for r in rows]


@router.get("/incidents/{incident_id}")
async def get_incident(incident_id: int, session: AsyncSession = Depends(get_session), scope=Depends(building_scope)):
    alerts = await _fetch(session, " AND a.incident_id = :i", {"i": incident_id}, scope, " ORDER BY a.first_seen")
    if not alerts:
        raise AppError(404, "incident_not_found", "Incident not found")
    inc = (await session.execute(text("SELECT i.id, i.root_asset_id, r.asset_ref AS root_ref, i.suspected_cause, i.opened_at "
                                      "FROM incidents i JOIN assets r ON r.id = i.root_asset_id WHERE i.id = :i"), {"i": incident_id})).mappings().one()
    return {**dict(inc), "alerts": [dict(a) for a in alerts]}