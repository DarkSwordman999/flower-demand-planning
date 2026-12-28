import os
from collections import Counter
from urllib.parse import urlparse
import json
from locust import HttpUser, task, between, events

statuses = Counter()
@events.request.add_listener
def response_count(response=None, exception=None, **kw):
    statuses[str(response.status_code) if response is not None else "transport_error"] += 1

@events.quitting.add_listener
def save_counts(environment, **kw):
    with open(os.environ["LOAD_COUNTS"], "w", encoding="utf-8") as f:
        json.dump(statuses, f)
class HeavyUser(HttpUser):
    def on_start(self):
        if urlparse(self.host or "").hostname not in ("127.0.0.1", "localhost", "::1"):
            raise RuntimeError("Нагрузочная проверка разрешена только на локальном тестовом сервере")

    wait_time = between(0.35, 0.75)
    @task
    def heavy(self):
        with self.client.get(os.environ["LOAD_PATH"], headers={"Authorization":"Bearer "+os.environ["LOAD_TOKEN"]},
                             name="authenticated-heavy", catch_response=True, timeout=10) as r:
            if r.status_code in (200, 429):
                r.success()
            else:
                r.failure(f"unexpected HTTP {r.status_code}")
