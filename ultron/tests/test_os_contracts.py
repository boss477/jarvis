from ultron.services.memory_store import MemoryStore
from ultron.services.connectors import ConnectorRegistry
from ultron.services.workers import WorkerRegistry
from ultron.services.routines import RoutineStore

def test_memory_persists_and_searches(tmp_path):
    path = tmp_path / "memory.jsonl"; store = MemoryStore(path)
    store.remember("PowerPoint is the presentation app")
    assert MemoryStore(path).search("presentation")[0]["text"].startswith("PowerPoint")

def test_memory_search_is_scoped_and_empty_query_is_rejected(tmp_path):
    store = MemoryStore(tmp_path / "memory.jsonl")
    store.remember("My preferred name is Sam", scope="whatsapp:111")
    assert store.search("preferred name", scope="whatsapp:111")
    assert store.search("preferred name", scope="whatsapp:222") == []
    try:
        store.search("   ", scope="whatsapp:111")
        assert False, "empty memory query must not enumerate saved facts"
    except ValueError:
        pass

def test_connector_requires_connection_and_capability():
    registry = ConnectorRegistry(); registry.register("gmail", {"draft"})
    try: registry.require("gmail", "draft"); assert False
    except PermissionError: pass
    registry.connect("gmail", "user@example.com")
    assert registry.require("gmail", "draft").account == "user@example.com"

def test_worker_selection():
    registry = WorkerRegistry(); registry.register("momo", {"windows"}); registry.set_online("momo")
    assert registry.choose("windows").name == "momo"

def test_routines_require_explicit_enable(tmp_path):
    store = RoutineStore(tmp_path / "routines.json")
    store.propose("morning brief", "summarize my day", "08:00")
    assert not store.items["morning brief"].enabled
    store.enable("morning brief")
    assert RoutineStore(tmp_path / "routines.json").items["morning brief"].enabled
