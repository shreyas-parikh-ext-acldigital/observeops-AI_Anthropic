import asyncio
import json
from collections import OrderedDict
from threading import RLock

import pytest
from fastapi.testclient import TestClient

import arq
import app.main as main
from app.config import Settings
from app.investigations import InvestigationStore, PostgresInvestigationStore, Record
from app.main import create_app
from tests.helpers import StubLLM
from app.worker import run_investigation


def test_postgres_record_payload_round_trips_private_access_context():
    store = PostgresInvestigationStore.__new__(PostgresInvestigationStore)
    store.max = 5
    store._d = OrderedDict()
    store._lock = RLock()
    record = Record(
        "inv-1",
        "alice",
        "session-1",
        "Investigate service errors",
        auth_context={"user": "alice", "integrations": ["aws"], "admin": False, "scopes": ["project:OPS"]},
    )
    record.status = "done"
    record.evidence = [{"evidence_id": "E1"}]
    record.report_md = "# report"

    loaded = store._hydrate(store._payload(record))

    assert loaded.status == "done" and loaded.evidence == record.evidence and loaded.report_md == record.report_md
    assert loaded.auth_context == record.auth_context
    assert "auth_context" not in loaded.public()


@pytest.mark.asyncio
async def test_worker_uses_saved_permissions_and_request_options():
    record = Record(
        "inv-2",
        "alice",
        "session-2",
        "Inspect AWS costs",
        auth_context={
            "user": "alice",
            "integrations": ["aws"],
            "admin": False,
            "scopes": ["project:OPS"],
            "page": 3,
            "page_size": 50,
            "deep": True,
        },
    )

    class Store:
        saves = 0

        def get(self, inv_id):
            return record if inv_id == record.id else None

        def persist(self, current):
            assert current is record
            self.saves += 1

    store = Store()

    class Agent:
        async def handle(self, query, principal, session_id, **options):
            assert query == record.query and session_id == record.session
            assert principal.user == "alice" and principal.integrations == ["aws"] and not principal.admin
            assert principal.scopes == ["project:OPS"]
            assert options == {"page": 3, "page_size": 50, "deep": True, "record": record}
            record.status = "done"
            record.response = {"mode": "investigate"}
            await asyncio.to_thread(store.persist, record)

    await run_investigation({"store": store, "agent": Agent()}, record.id)

    assert record.status == "done" and store.saves == 2


def test_investigate_enqueues_durable_job_with_scoped_principal(tmp_path, monkeypatch):
    class PersistentStore(InvestigationStore):
        def initialize(self):
            pass

        def close(self):
            pass

        def persist(self, record):
            self.saved = record

    store = PersistentStore(str(tmp_path))
    monkeypatch.setattr(main, "PostgresInvestigationStore", lambda *args: store)

    class Queue:
        def __init__(self):
            self.jobs = []

        async def enqueue_job(self, name, *args, **kwargs):
            self.jobs.append((name, args, kwargs))
            return object()

        async def aclose(self):
            pass

    queue = Queue()

    async def create_pool(_):
        return queue

    monkeypatch.setattr(arq, "create_pool", create_pool)

    class Registry:
        async def aclose(self):
            pass

    settings = Settings(
        _env_file=None,
        data_dir=str(tmp_path),
        auth_disabled=False,
        api_keys=json.dumps({"alice-key": {"user": "alice", "integrations": ["aws"], "scopes": ["project:OPS"]}}),
        job_queue_enabled=True,
        database_url="postgresql://observeops:local@localhost/observeops",
    )
    app = create_app(settings, Registry(), StubLLM(available=False), rag=None)

    with TestClient(app) as client:
        response = client.post(
            "/investigate",
            headers={"X-API-Key": "alice-key"},
            json={"query": "Investigate AWS", "page": 2, "page_size": 50, "deep": True},
        )
        assert response.status_code == 202
        inv_id = response.json()["investigation_id"]
        assert queue.jobs == [("run_investigation", (inv_id,), {"_job_id": f"investigation:{inv_id}"})]
        assert store.saved.auth_context == {
            "user": "alice",
            "integrations": ["aws"],
            "admin": False,
            "scopes": ["project:OPS"],
            "page": 2,
            "page_size": 50,
            "deep": True,
        }
        assert client.get(f"/investigations/{inv_id}", headers={"X-API-Key": "alice-key"}).status_code == 200
