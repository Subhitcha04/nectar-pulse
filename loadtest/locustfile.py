"""Load test for Nectar Pulse.   pip install locust

  locust -f loadtest/locustfile.py --headless -u 60 -r 10 -t 120s --host http://localhost:8000 --csv loadtest/out/run

Mix (weights): 6 dashboard users (reads) : 1 ingest client (writes). Reads are what people feel; ingest is what must not fall behind.

WARNING: ingest rows use ts = now, so the run leaves fake 'power' readings in your DB and moves lastseen to now.
Run loadtest/cleanup.ps1 afterwards (it deletes everything newer than the demo data and resets lastseen).
"""
import random
import time
from datetime import datetime, timezone

from locust import HttpUser, between, task

MANAGER = {"email": "manager@nectardemo.com", "password": "Manager#12345"}
ADMIN = {"email": "admin@nectardemo.com", "password": "Admin#12345"}
BATCH = 500


def _login(client, creds):
    r = client.post("/auth/login", json=creds, name="POST /auth/login")
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


class Dashboard(HttpUser):
    """A manager clicking around: portfolio most, then alerts, then one asset's detail."""
    weight = 6
    wait_time = between(0.5, 2.0)

    def on_start(self):
        self.h = _login(self.client, MANAGER)
        rows = self.client.get("/health/summary", headers=self.h, name="GET /health/summary").json()["assets"]
        self.ids = [a["asset_id"] for a in rows] or [1]
        al = self.client.get("/alerts?state=active&limit=20", headers=self.h, name="GET /alerts").json()
        self.alerts = [a["id"] for a in al]

    @task(5)
    def portfolio(self):
        self.client.get("/health/summary", headers=self.h, name="GET /health/summary")

    @task(3)
    def alerts(self):
        self.client.get("/alerts?state=active&limit=100", headers=self.h, name="GET /alerts")

    @task(3)
    def asset(self):
        i = random.choice(self.ids)
        self.client.get(f"/assets/{i}/health", headers=self.h, name="GET /assets/{id}/health")
        self.client.get(f"/assets/{i}/health/history?hours=336", headers=self.h, name="GET /assets/{id}/health/history")

    @task(1)
    def explanation(self):
        if self.alerts:
            self.client.get(f"/alerts/{random.choice(self.alerts)}/explanation", headers=self.h, name="GET /alerts/{id}/explanation")

    @task(1)
    def work_orders(self):
        self.client.get("/work-orders?state=active", headers=self.h, name="GET /work-orders")


class Gateway(HttpUser):
    """An integration client posting batches of 500 readings (metric 'power', valid for every asset type)."""
    weight = 1
    wait_time = between(0.2, 0.5)

    def on_start(self):
        self.h = _login(self.client, ADMIN)
        self.refs = [a["asset_ref"] for a in self.client.get("/assets?limit=200", headers=self.h, name="GET /assets").json()] or ["PU-B1-01"]

    @task
    def post_batch(self):
        now = int(time.time() * 1000)
        rows = [{"asset_ref": random.choice(self.refs), "raw_tag": "power", "ts": datetime.fromtimestamp((now - random.randint(0, 60_000)) / 1000, tz=timezone.utc).isoformat(), "value": round(random.uniform(1, 12), 2)}
                for _ in range(BATCH)]
        with self.client.post("/ingest/readings", json={"source": "api", "readings": rows}, headers=self.h, name=f"POST /ingest/readings ({BATCH} rows)",
                              catch_response=True) as r:
            if r.status_code != 202:
                r.failure(f"{r.status_code} {r.text[:120]}")
            elif r.json()["accepted"] < BATCH * 0.9:
                r.failure(f"only {r.json()['accepted']}/{BATCH} accepted: {r.json()['reasons']}")