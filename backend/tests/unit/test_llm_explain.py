import json

import httpx

from app.llm import explain as X

EV = {"alert": {"id": 7, "asset_id": 1, "kind": "health", "severity": "critical", "message": "PU-B2-02 health 32/100", "incident_id": None,
                "asset_ref": "PU-B2-02", "asset_type": "pump", "criticality": "normal"},
      "factors": ["vibration", "power"], "notes": [], "cascade_with": ["CH-B2-02"],
      "facts": {"score": 32.4, "p_fail": 0.8, "rul_hours": 57.0, "band": "critical"}}


def mock(payload, status=200):
    def h(req):
        assert "key=" not in str(req.url) and req.headers["x-goog-api-key"] == "k"   # the key must never be in the URL
        return httpx.Response(status, json=payload)
    return httpx.AsyncClient(transport=httpx.MockTransport(h))


def gem(obj):
    return {"candidates": [{"content": {"parts": [{"text": obj if isinstance(obj, str) else json.dumps(obj)}]}}]}


GOOD = {"summary": "Pump vibration is high.", "likely_cause": "bearing wear", "actions": ["check bearings"], "skills": ["fitter"],
        "tools": ["analyser"], "evidence_used": ["vibration"]}


def test_template_is_grounded_and_complete():
    t = X.template(EV)
    assert t.source == "template" and "CH-B2-02" in t.summary and "57 h" in t.summary
    assert "misalignment" in t.likely_cause and t.skills and t.tools and t.actions


async def test_llm_answer_accepted_and_numbers_stamped_by_us(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    exp = await X.call_gemini(EV, mock(gem({**GOOD, "facts": {"score": 99}})))
    assert exp.source == "llm" and exp.facts["score"] == 32.4          # model-supplied facts are overwritten


async def test_hallucinated_evidence_is_rejected(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    assert await X.call_gemini(EV, mock(gem({**GOOD, "evidence_used": ["vibration", "refrigerant_pressure"]}))) is None


async def test_bad_json_http_error_and_no_key_all_fall_back(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    assert await X.call_gemini(EV, mock(gem("not json"))) is None
    assert await X.call_gemini(EV, mock({"error": "quota"}, 429)) is None
    assert await X.call_gemini(EV, mock(gem({"summary": "x"}))) is None      # schema violation
    monkeypatch.delenv("GEMINI_API_KEY")
    out = await X.explain({**EV, "alert": {**EV["alert"], "id": 8}})
    assert out.source == "template"