"""Owner observation store: append-only JSONL event log, drafts file, OS writer lock."""
import datetime
import json
import os
import uuid

VERDICTS = ("Pass", "Bug found", "Deferred", "Note")
TYPES = ("verdict", "note", "evidence", "session")


class StoreReadOnly(RuntimeError):
    pass


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _atomic_write_json(path, data):
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class FileLock:
    """Exclusive lock held on an open handle: released by the OS when the holder dies."""

    def __init__(self, path):
        self.path = path
        self.fh = None

    def acquire(self):
        if self.fh:
            return True
        fh = open(self.path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        self.fh = fh
        return True

    def release(self):
        if not self.fh:
            return
        try:
            if os.name == "nt":
                import msvcrt
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        self.fh.close()
        self.fh = None


class Store:
    def __init__(self, events_path, drafts_path):
        self.events_path = os.path.realpath(events_path)
        self.drafts_path = os.path.realpath(drafts_path)
        self.lock = FileLock(self.events_path + ".lock")
        self.writer_info = self.events_path + ".writer.json"
        self.writable = False
        self.events, self.corrupt, self.drafts = [], [], {}
        self.conflict = None        # recovery file path while the log was changed externally
        self.draft_notice = ""
        self.recovery_path = None
        self._private_drafts = {}
        self._corrupt_drafts = False
        self._size, self._tail = 0, b""
        self._mtime = None

    # -- lifecycle -------------------------------------------------------
    def open(self):
        os.makedirs(os.path.dirname(self.events_path), exist_ok=True)
        self.take_over()
        self.reload()
        try:
            with open(self.drafts_path, encoding="utf-8") as f:
                value = json.load(f)
            if (not isinstance(value, dict) or not isinstance(value.get("drafts", {}), dict)
                    or any(not isinstance(k, str) or not isinstance(v, str)
                           for k, v in value.get("drafts", {}).items())):
                raise ValueError("drafts must be a mapping of case keys to text")
            self.drafts = dict(value.get("drafts", {}))
        except FileNotFoundError:
            self.drafts = {}
        except (ValueError, AttributeError, TypeError) as error:
            # Preserve corrupt bytes before any subsequent draft save.
            if self.writable:
                saved = self.drafts_path + ".corrupt-" + uuid.uuid4().hex + ".json"
                os.replace(self.drafts_path, saved)
                self.draft_notice = f"Unreadable drafts preserved in {saved}: {error}"
            else:
                self.draft_notice = "Unreadable drafts preserved unchanged; this instance is read-only."
                self._corrupt_drafts = True
            self.drafts = {}
        return self

    def take_over(self):
        """Try to become the writer. Fails (False) while another live instance holds the lock."""
        self.writable = self.lock.acquire()
        if self.writable:
            _atomic_write_json(self.writer_info, {"pid": os.getpid(), "since": utc_now()})
        return self.writable

    def holder(self):
        try:
            with open(self.writer_info, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def close(self):
        self.lock.release()
        self.writable = False

    # -- reading ---------------------------------------------------------
    def reload(self):
        """Re-read the whole log. Unparseable lines (including a truncated tail) are kept, never removed."""
        try:
            with open(self.events_path, "rb") as f:
                raw = f.read()
        except FileNotFoundError:
            raw = b""
        events, corrupt, offset = [], [], 0
        for line in raw.split(b"\n"):
            if line.strip():
                try:
                    ev = json.loads(line.decode("utf-8"))
                    if not isinstance(ev, dict) or "id" not in ev:
                        raise ValueError("not an event")
                    events.append(ev)
                except ValueError:
                    corrupt.append((offset, line.decode("utf-8", "replace")))
            offset += len(line) + 1
        self.events, self.corrupt = events, corrupt
        self._size, self._tail = len(raw), raw[-64:]
        try:
            self._mtime = os.stat(self.events_path).st_mtime_ns
        except FileNotFoundError:
            self._mtime = None
        self.conflict = None

    def _changed_externally(self):
        """None if unchanged, 'grew' for a clean append by someone else, 'rewritten' otherwise."""
        try:
            size = os.path.getsize(self.events_path)
        except FileNotFoundError:
            size = 0
        if size == self._size:
            now = os.stat(self.events_path).st_mtime_ns if os.path.exists(self.events_path) else None
            return None if now == self._mtime else "rewritten"
        if size < self._size:
            return "rewritten"
        with open(self.events_path, "rb") as f:
            f.seek(self._size - len(self._tail))
            return "grew" if f.read(len(self._tail)) == self._tail else "rewritten"

    def history(self, key):
        return [e for e in self.events if _key(e) == key]

    def latest_verdict(self, key):
        for e in reversed(self.events):
            if e.get("type") == "verdict" and _key(e) == key:
                return e.get("verdict")
        return None

    def latest_notes(self, key):
        """Notes to agent as last recorded with a result or on their own."""
        for e in reversed(self.events):
            if e.get("type") in ("verdict", "note") and _key(e) == key:
                return e.get("notes_to_agent") or ""
        return ""

    # -- writing ---------------------------------------------------------
    def append(self, case_id, type, mode=None, verdict=None, notes_to_agent="",
               build=None, session=None, evidence=None, ref=None):
        """Append one event. Never edits an existing line; never gated on game/session state."""
        if not self.writable:
            raise StoreReadOnly("this panel is read-only: another instance holds the writer lock")
        if type not in TYPES or (verdict is not None and verdict not in VERDICTS):
            raise ValueError(f"bad event type/verdict: {type!r}/{verdict!r}")
        ev = {"id": uuid.uuid4().hex, "ts": utc_now(), "case_id": case_id, "mode": mode,
              "type": type, "verdict": verdict, "notes_to_agent": notes_to_agent,
              "build": build or {}, "session": session, "evidence": evidence or {}, "ref": ref}
        line = (json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8")
        if self.conflict is None:
            change = self._changed_externally()
            if change == "grew":
                self.reload()
            elif change == "rewritten":
                self.conflict = f"{self.events_path}.recovered-{os.getpid()}-{uuid.uuid4().hex[:6]}.jsonl"
        if self.conflict:
            # The log was rewritten outside the panel: keep it untouched, save here instead.
            with open(self.conflict, "ab") as f:
                f.write(line)
                f.flush()
                os.fsync(f.fileno())
            ev["saved_to"] = self.conflict
            self.events.append(ev)
            return ev
        with open(self.events_path, "ab") as f:
            if self._tail and not self._tail.endswith(b"\n"):
                f.write(b"\n")       # leave a truncated trailing line intact on its own line
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
        self.reload()
        return ev

    def set_draft(self, key, text):
        if self.writable and self._corrupt_drafts:
            saved = self.drafts_path + ".corrupt-" + uuid.uuid4().hex + ".json"
            if os.path.exists(self.drafts_path):
                os.replace(self.drafts_path, saved)
                self.draft_notice = f"Unreadable drafts preserved in {saved}"
            self._corrupt_drafts = False
        if self.drafts.get(key, "") == text and not (self.writable and self._private_drafts):
            return
        drafts = dict(self.drafts)
        if self.writable and self._private_drafts:
            # A read-only window became writer: retain the previous writer's
            # newer drafts for other cases, then apply only this window's edits.
            try:
                with open(self.drafts_path, encoding="utf-8") as stream:
                    canonical = json.load(stream)
                drafts = dict(canonical["drafts"])
                if any(not isinstance(k, str) or not isinstance(v, str) for k, v in drafts.items()):
                    raise ValueError("invalid draft text")
            except FileNotFoundError:
                drafts = {}
            except (ValueError, TypeError, KeyError):
                saved = self.drafts_path + ".corrupt-" + uuid.uuid4().hex + ".json"
                os.replace(self.drafts_path, saved)
                self.draft_notice = f"Unreadable drafts preserved in {saved}"
                drafts = {}
            for changed_key, changed_text in self._private_drafts.items():
                if changed_text:
                    drafts[changed_key] = changed_text
                else:
                    drafts.pop(changed_key, None)
        if text:
            drafts[key] = text
        else:
            drafts.pop(key, None)
        if not self.writable:
            # Never overwrite the active writer's drafts. Preserve this window's
            # text in its own recovery file, including when it closes read-only.
            if self.recovery_path is None:
                self.recovery_path = self.drafts_path + f".readonly-{os.getpid()}-{uuid.uuid4().hex}.json"
            target = self.recovery_path
        else:
            target = self.drafts_path
        _atomic_write_json(target, {"schema_version": 1, "drafts": drafts})
        self.drafts = drafts  # commit only after durable write; a failed save can retry
        if self.writable:
            self._private_drafts.clear()
        else:
            self._private_drafts[key] = text


def _key(e):
    return f"{e.get('case_id')}@{e['mode']}" if e.get("mode") else e.get("case_id")
