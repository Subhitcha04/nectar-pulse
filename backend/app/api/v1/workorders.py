"""Work orders: create from an alert, assign, start, close.  Optimistic locking (E21).

LOCKING: every mutation carries the `version` the client last saw and runs
    UPDATE work_orders SET ..., version = version + 1 WHERE id = :id AND version = :v
rowcount 0 means someone else changed it first -> 409 VERSION_CONFLICT with the CURRENT state/version in `details`, so the UI
can show 'Priya just assigned this' instead of silently overwriting.  No SELECT ... FOR UPDATE: nothing is held while a human thinks.
"""
import json
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.deps import building_scope, get_current_user, require_role
from app.core.errors import AppError
from app.workorders import rules as R

router = APIRouter(tags=["work-orders"], dependencies=[Depends(get_current_user)])

SEL = ("SELECT w.id, w.asset_id, s.asset_ref, s.building_id, w.alert_id, w.incident_id, w.assignee_id, u.full_name AS assignee_name, "
       "w.state, w.priority, w.title, w.recommended_skills, w.recommended_tools, w.closure_code, w.closure_notes, w.version, "
       "w.created_at, w.closed_at FROM work_orders w JOIN assets s ON s.id = w.asset_id LEFT JOIN users u ON u.id = w.assignee_id ")


class WorkOrder(BaseModel):
    id: int
    asset_id: int
    asset_ref: str
    building_id: int
    alert_id: int | None
    incident_id: int | None
    assignee_id: int | None
    assignee_name: str | None
    state: str
    priority: str
    title: str
    recommended_skills: list[str] | None
    recommended_tools: list[str] | None
    closure_code: str | None
    closure_notes: str | None
    version: int
    created_at: datetime
    closed_at: datetime | None


def _out(r) -> dict:
    d = dict(r)
    for k in ("recommended_skills", "recommended_tools"):
        if isinstance(d[k], str):
            d[k] = json.loads(d[k])
    return d


async def _get(session, wo_id: int, scope) -> dict:
    q = text(SEL + "WHERE w.id = :i" + ("" if scope is None else " AND s.building_id IN :b"))
    p: dict = {"i": wo_id}
    if scope is not None:
        q, p["b"] = q.bindparams(bindparam("b", expanding=True)), list(scope) or [-1]
    row = (await session.execute(q, p)).mappings().first()
    if row is None:
        raise AppError(404, "WORK_ORDER_NOT_FOUND", "Work order not found")
    return _out(row)


async def _audit(session, user, wo_id, action, diff):
    await session.execute(text("INSERT INTO audit_log (actor_id, entity, entity_id, action, diff) VALUES (:u,'work_order',:i,:a,:d)"),
                          {"u": user.id, "i": wo_id, "a": action, "d": json.dumps(diff, default=str)})


async def _event(session, asset_id, wo_id, action):
    await session.execute(text("INSERT INTO maintenance_events (asset_id, work_order_id, ts, action) VALUES (:a,:w,UTC_TIMESTAMP(3),:t)"),
                          {"a": asset_id, "w": wo_id, "t": action[:255]})


async def _versioned_update(session, wo: dict, version: int, sets: str, params: dict) -> None:
    """Apply `sets` only if the row is still at `version`; otherwise 409 carrying the current row."""
    if wo["version"] != version:        # cheap early exit: the client's copy is already stale
        raise _conflict(wo)
    res = await session.execute(text(f"UPDATE work_orders SET {sets}, version = version + 1 WHERE id = :id AND version = :v"),
                                {**params, "id": wo["id"], "v": version})
    if res.rowcount == 0:               # lost the race between our SELECT and UPDATE
        await session.rollback()        # PITFALL: REPEATABLE READ keeps our old snapshot; end the transaction to see the winner's row
        cur = (await session.execute(text(SEL + "WHERE w.id = :i"), {"i": wo["id"]})).mappings().first()
        raise _conflict(_out(cur))


def _conflict(cur: dict) -> AppError:
    return AppError(409, "VERSION_CONFLICT", "This work order was changed by someone else; reload and retry",
                    {"current_version": cur["version"], "current_state": cur["state"], "current_assignee_id": cur["assignee_id"]})


def _transition(wo: dict, action: str) -> str:
    new = R.next_state(wo["state"], action)
    if new is None:
        raise AppError(409, "INVALID_TRANSITION", f"Cannot {action} a work order that is {wo['state']}")
    return new


def _can_work_on(user, wo) -> None:
    """Technicians only touch work orders assigned to them; managers/admins (already scope-filtered) touch any."""
    if user.role == "technician" and wo["assignee_id"] != user.id:
        raise AppError(403, "FORBIDDEN", "This work order is not assigned to you")


# ----------------------------------------------------------------------------- create / read
class CreateBody(BaseModel):
    alert_id: int | None = None
    asset_id: int | None = None
    title: str | None = Field(None, max_length=160)
    priority: Literal["low", "medium", "high", "critical"] | None = None


@router.post("/work-orders", response_model=WorkOrder, status_code=201)
async def create(body: CreateBody, session: AsyncSession = Depends(get_session),
                 user=Depends(require_role("admin", "manager")), scope=Depends(building_scope)):
    if (body.alert_id is None) == (body.asset_id is None):
        raise AppError(422, "VALIDATION_ERROR", "Give exactly one of alert_id or asset_id")
    alert = None
    if body.alert_id:
        alert = (await session.execute(text("SELECT id, asset_id, incident_id, severity, message, state FROM alerts WHERE id = :i"),
                                       {"i": body.alert_id})).mappings().first()
        if alert is None:
            raise AppError(404, "ALERT_NOT_FOUND", "Alert not found")
    asset_id = alert["asset_id"] if alert else body.asset_id
    a = (await session.execute(text("SELECT id, asset_ref, asset_type, building_id, criticality FROM assets WHERE id = :i"),
                               {"i": asset_id})).mappings().first()
    if a is None or (scope is not None and a["building_id"] not in scope):
        raise AppError(404, "ASSET_NOT_FOUND", "Asset not found")                    # out of scope looks the same as missing
    if alert:
        dup = (await session.execute(text("SELECT id FROM work_orders WHERE alert_id = :i AND state <> 'closed' LIMIT 1"), {"i": alert["id"]})).scalar()
        if dup:
            raise AppError(409, "WORK_ORDER_EXISTS", "An open work order already exists for this alert", {"work_order_id": dup})
    skills, tools = R.defaults_for(a["asset_type"])
    title = body.title or (alert["message"][:160] if alert else f"Inspect {a['asset_ref']}")
    prio = body.priority or R.priority_for(alert["severity"] if alert else "warning", a["criticality"])
    res = await session.execute(text(
        "INSERT INTO work_orders (asset_id, alert_id, incident_id, priority, title, recommended_skills, recommended_tools) "
        "VALUES (:a,:al,:inc,:p,:t,:s,:tl)"),
        {"a": asset_id, "al": alert and alert["id"], "inc": alert and alert["incident_id"], "p": prio, "t": title,
         "s": json.dumps(skills), "tl": json.dumps(tools)})
    wid = res.lastrowid
    await _audit(session, user, wid, "create", {"alert_id": body.alert_id, "priority": prio})
    await _event(session, asset_id, wid, f"Work order #{wid} opened: {title}")
    if alert and alert["state"] == "open":                                           # someone is on it: stop paging
        await session.execute(text("UPDATE alerts SET state='acknowledged' WHERE id = :i AND state='open'"), {"i": alert["id"]})
    await session.commit()
    return await _get(session, wid, scope)


@router.get("/work-orders", response_model=list[WorkOrder])
async def list_orders(state: str | None = Query(None, pattern="^(open|assigned|in_progress|closed|active)$"),
                      assignee_id: int | None = None, mine: bool = False, asset_id: int | None = None,
                      limit: int = Query(100, ge=1, le=500), session: AsyncSession = Depends(get_session),
                      user=Depends(get_current_user), scope=Depends(building_scope)):
    where, p = "WHERE 1=1", {"lim": limit}
    if state == "active":
        where += " AND w.state <> 'closed'"
    elif state:
        where, p["st"] = where + " AND w.state = :st", state
    if mine:
        where, p["me"] = where + " AND w.assignee_id = :me", user.id
    elif assignee_id:
        where, p["as_"] = where + " AND w.assignee_id = :as_", assignee_id
    if asset_id:
        where, p["aid"] = where + " AND w.asset_id = :aid", asset_id
    q = text(SEL + where + (" AND s.building_id IN :b" if scope is not None else "") +
             " ORDER BY FIELD(w.priority,'critical','high','medium','low'), w.created_at DESC LIMIT :lim")
    if scope is not None:
        q, p["b"] = q.bindparams(bindparam("b", expanding=True)), list(scope) or [-1]
    return [_out(r) for r in (await session.execute(q, p)).mappings().all()]


@router.get("/work-orders/{wo_id}")
async def detail(wo_id: int, session: AsyncSession = Depends(get_session), scope=Depends(building_scope)):
    wo = await _get(session, wo_id, scope)
    ev = (await session.execute(text("SELECT ts, action FROM maintenance_events WHERE work_order_id = :i ORDER BY ts, id"), {"i": wo_id})).mappings().all()
    au = (await session.execute(text("SELECT a.ts, a.action, u.full_name AS actor, a.diff FROM audit_log a LEFT JOIN users u ON u.id = a.actor_id "
                                     "WHERE a.entity='work_order' AND a.entity_id = :i ORDER BY a.ts, a.id"), {"i": wo_id})).mappings().all()
    return {**WorkOrder(**wo).model_dump(), "events": [dict(e) for e in ev],
            "audit": [{**dict(a), "diff": json.loads(a["diff"]) if isinstance(a["diff"], str) else a["diff"]} for a in au]}


# ----------------------------------------------------------------------------- mutate
class AssignBody(BaseModel):
    assignee_id: int
    version: int


@router.post("/work-orders/{wo_id}/assign", response_model=WorkOrder)
async def assign(wo_id: int, body: AssignBody, session: AsyncSession = Depends(get_session),
                 user=Depends(require_role("admin", "manager")), scope=Depends(building_scope)):
    wo = await _get(session, wo_id, scope)
    new = _transition(wo, "assign")
    tgt = (await session.execute(text("SELECT id, full_name, role, is_active FROM users WHERE id = :i"), {"i": body.assignee_id})).mappings().first()
    if tgt is None or not tgt["is_active"] or tgt["role"] == "admin":
        raise AppError(422, "INVALID_ASSIGNEE", "Assignee must be an active manager or technician")
    ok = (await session.execute(text("SELECT 1 FROM user_buildings WHERE user_id = :u AND building_id = :b"),
                                {"u": tgt["id"], "b": wo["building_id"]})).scalar()
    if not ok:
        raise AppError(422, "INVALID_ASSIGNEE", f"{tgt['full_name']} has no access to this building")
    await _versioned_update(session, wo, body.version, "assignee_id = :as_, state = :st", {"as_": tgt["id"], "st": new})
    await _audit(session, user, wo_id, "assign", {"from": wo["assignee_id"], "to": tgt["id"]})
    await _event(session, wo["asset_id"], wo_id, f"Assigned to {tgt['full_name']}")
    await session.commit()
    return await _get(session, wo_id, scope)


class VersionBody(BaseModel):
    version: int


@router.post("/work-orders/{wo_id}/start", response_model=WorkOrder)
async def start(wo_id: int, body: VersionBody, session: AsyncSession = Depends(get_session),
                user=Depends(get_current_user), scope=Depends(building_scope)):
    wo = await _get(session, wo_id, scope)
    _can_work_on(user, wo)
    new = _transition(wo, "start")
    await _versioned_update(session, wo, body.version, "state = :st", {"st": new})
    await _audit(session, user, wo_id, "start", {})
    await _event(session, wo["asset_id"], wo_id, f"Work started by {user.full_name}")
    await session.commit()
    return await _get(session, wo_id, scope)


class CloseBody(BaseModel):
    version: int
    closure_code: Literal["fixed", "false_alarm", "sensor_fault", "not_reproduced"]
    closure_notes: str | None = None


@router.post("/work-orders/{wo_id}/close", response_model=WorkOrder)
async def close(wo_id: int, body: CloseBody, session: AsyncSession = Depends(get_session),
                user=Depends(get_current_user), scope=Depends(building_scope)):
    wo = await _get(session, wo_id, scope)
    _can_work_on(user, wo)
    _transition(wo, "close")
    notes = (body.closure_notes or "").strip()
    if body.closure_code == "fixed" and len(notes) < R.MIN_NOTES:
        raise AppError(422, "NOTES_REQUIRED", f"Describe what was done (at least {R.MIN_NOTES} characters) to close as 'fixed'")
    await _versioned_update(session, wo, body.version, "state = 'closed', closure_code = :c, closure_notes = :n, closed_at = UTC_TIMESTAMP(3)",
                            {"c": body.closure_code, "n": notes or None})
    if wo["alert_id"]:                      # the alert follows the work order, except when we could not reproduce the problem
        new_alert = "acknowledged" if body.closure_code == "not_reproduced" else "resolved"
        await session.execute(text("UPDATE alerts SET state = :s WHERE id = :i AND state <> 'resolved'"), {"s": new_alert, "i": wo["alert_id"]})
    await _audit(session, user, wo_id, "close", {"code": body.closure_code})
    await _event(session, wo["asset_id"], wo_id, f"Closed ({body.closure_code}): {notes[:150]}" if notes else f"Closed ({body.closure_code})")
    await session.commit()
    return await _get(session, wo_id, scope)


@router.get("/assets/{asset_id}/maintenance")
async def maintenance_history(asset_id: int, limit: int = Query(50, ge=1, le=200), session: AsyncSession = Depends(get_session),
                              scope=Depends(building_scope)):
    a = (await session.execute(text("SELECT building_id FROM assets WHERE id = :i"), {"i": asset_id})).first()
    if a is None or (scope is not None and a.building_id not in scope):
        raise AppError(404, "ASSET_NOT_FOUND", "Asset not found")
    rows = (await session.execute(text("SELECT id, work_order_id, ts, action FROM maintenance_events WHERE asset_id = :a ORDER BY ts DESC, id DESC LIMIT :l"),
                                  {"a": asset_id, "l": limit})).mappings().all()
    return [dict(r) for r in rows]