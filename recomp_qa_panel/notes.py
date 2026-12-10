"""Read-only view of the agent-written notes file (notes_to_user). The panel never writes it."""
import json
import os


class AgentNotes:
    def __init__(self, path):
        self.path = path
        self.notes = {}
        self.error = None
        self._sig = None
        self.maybe_reload()

    def _signature(self):
        try:
            st = os.stat(self.path)
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def maybe_reload(self):
        """Reload when the file's mtime/size changed since the last read. Returns True if so."""
        sig = self._signature()
        if sig == self._sig:
            return False
        self._sig = sig
        if sig is None:
            changed, self.notes, self.error = bool(self.notes), {}, None
            return changed
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            notes = data.get("notes", {}) if isinstance(data, dict) else None
            if not isinstance(notes, dict):
                raise ValueError("expected {\"notes\": {case_id: text}}")
        except (OSError, ValueError) as e:
            self.error = f"{self.path}: {e} (showing last good notes)"
            return True
        self.error = None
        self.notes = {k: v if isinstance(v, str) else json.dumps(v) for k, v in notes.items()}
        return True

    def for_case(self, case):
        """Notes for a case: the plain id entry, then a mode-specific 'id@mode' entry."""
        parts = [self.notes.get(case.id)]
        if case.mode:
            parts.append(self.notes.get(case.key))
        return "\n\n".join(p for p in parts if p)
