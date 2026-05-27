import json, os, time, uuid
from pathlib import Path

class TraceWriter:
    def __init__(self, run_id: str | None = None, base_dir: str | None = None):
        self.run_id = run_id or str(uuid.uuid4())[:8]
        base = base_dir or os.environ.get("TRACE_DIR", "data/agent_runs")
        if not Path(base).is_absolute():
            base = str(Path(__file__).parent.parent.parent / base)
        self.dir = Path(base) / self.run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.f = self.dir / "trace.jsonl"

    def emit(self, event: str, payload: dict):
        with self.f.open("a") as f:
            f.write(json.dumps({"ts": time.time(), "event": event, **payload}) + "\n")

    def write_summary(self, summary: dict):
        (self.dir / "summary.json").write_text(json.dumps(summary, indent=2))
