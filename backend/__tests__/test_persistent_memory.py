import tempfile, pathlib
from backend.agent.persistent_memory import PersistentMemory

def test_save_recall_forget():
    with tempfile.TemporaryDirectory() as d:
        m = PersistentMemory(memory_dir=d)
        eid = m.save("TSLA chopped on Friday", tags=["TSLA", "lesson"])
        recalled = m.recall(query="chopped", tags=["TSLA"])
        assert any(r["id"] == eid for r in recalled)
        assert m.forget(eid) is True
        assert m.recall(query="chopped", tags=["TSLA"]) == []
