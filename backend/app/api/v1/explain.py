"""GET /alerts/{id}/explanation  and  POST /work-orders/{id}/recommendations."""
import json

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.deps import building_scope, get_current_user, require_role
from app.core.errors import AppError
from app.llm import explain as X

router = APIRouter(tags=["explanations"], dependencies=[Depends(get_current_user)])


async def _alert_ev(session, alert_id: int, scope):
    row = (await session.execute(text("SELECT s.building_id FROM alerts a JOIN assets s ON s.id = a.asset_id WHERE a.id = :i"), {"i": alert_id})).first()
    if row is None or (scope is not None and row.building_id not in scope):
        raise AppError(404, "ALERT_NOT_FOUND", "Alert not found")
    return await X.build_evidence(session, alert_id)


@router.get("/alerts/{alert_id}/explanation")
async def alert_explanation(alert_id: int, llm: bool = True, session: AsyncSession = Depends(get_session), scope=Depends(building_scope)):
    ev = await _alert_ev(session, alert_id, scope)
    return (await X.explain(ev, use_llm=llm)).model_dump()


@router.post("/work-orders/{wo_id}/recommendations")
async def refresh_recommendations(wo_id: int, session: AsyncSession = Depends(get_session),
                                  user=Depends(require_role("admin", "manager")), scope=Depends(building_scope)):
    """Replace a work order's skills/tools with the explanation's. Advisory fields: no version check, but audited."""
    wo = (await session.execute(text("SELECT w.alert_id, w.state, s.building_id FROM work_orders w JOIN assets s ON s.id = w.asset_id WHERE w.id = :i"),
                                {"i": wo_id})).mappings().first()
    if wo is None or (scope is not None and wo["building_id"] not in scope):
        raise AppError(404, "WORK_ORDER_NOT_FOUND", "Work order not found")
    if not wo["alert_id"]:
        raise AppError(422, "NO_ALERT", "This work order has no alert to explain")
    if wo["state"] == "closed":
        raise AppError(409, "INVALID_TRANSITION", "Work order is closed")
    exp = await X.explain(await X.build_evidence(session, wo["alert_id"]))
    await session.execute(text("UPDATE work_orders SET recommended_skills = :s, recommended_tools = :t WHERE id = :i"),
                          {"s": json.dumps(exp.skills), "t": json.dumps(exp.tools), "i": wo_id})
    await session.execute(text("INSERT INTO audit_log (actor_id, entity, entity_id, action, diff) VALUES (:u,'work_order',:i,'recommendations',:d)"),
                          {"u": user.id, "i": wo_id, "d": json.dumps({"source": exp.source})})
    await session.commit()
    return {"source": exp.source, "skills": exp.skills, "tools": exp.tools, "actions": exp.actions}