import json
from pathlib import Path


class CycleJournal:
    limit = 250

    def __init__(self, path="cycles.json"):
        self.path = Path(path)
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.entries = data[-self.limit:] if isinstance(data, list) else []
        except (OSError, ValueError):
            self.entries = []

    def append(self, entry):
        self.entries = [*self.entries, entry][-self.limit:]
        temporary = self.path.with_suffix(".json.tmp")
        try:
            temporary.write_text(json.dumps(self.entries, ensure_ascii=False), encoding="utf-8")
            temporary.replace(self.path)
        except OSError as exc:
            print(f"[!] Could not save cycle journal: {exc}")
