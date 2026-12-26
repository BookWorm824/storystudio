"""Keeps made sounds safe. Every sound is put away on the disk the moment it is made (with what
it cost and what it was made from), so a crash or a power cut in the middle of a run loses
nothing: the run is picked up again and only what is missing is made (and paid for)."""
import hashlib
import json
import os
import shutil
import threading
import time
from pathlib import Path

from ss_core import StoryError, log, log_error


class Later(StoryError):
    """The run can't go on right now (no internet). Unlike other stops, everything stays as
    it is, so that "Carry on" picks it up exactly here."""


def flush(path):
    """Really on the disk, not only in Windows' memory (which a power cut empties)."""
    try:
        with open(path, "r+b") as f:
            os.fsync(f.fileno())
    except OSError:
        pass


def write_text(path, text):
    """Replaces a file in one go: after a crash it is the old one or the new one, never half."""
    path = Path(path)
    tmp = path.with_name(f"{path.name}.{os.getpid()}_{threading.get_ident()}.new")
    try:
        with open(tmp, "w", encoding="utf8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(8):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:              # a virus scanner is looking at it
                time.sleep(0.15 * (attempt + 1))
        path.write_text(text, encoding="utf8")
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _twin(src, dst):
    """The same file under a second name (no extra space), or a copy where that can't be."""
    try:
        os.unlink(dst)
    except FileNotFoundError:
        pass
    try:
        os.link(src, dst)
    except OSError:
        shutil.copyfile(src, dst)


class Kept:
    """The sounds of the run that is going on, in <work>/made."""

    def __init__(self, work):
        self.dir = Path(work) / "made"
        self.used = set()                        # sounds this run made or was given back

    # --- the run itself
    def _aside(self):
        """Sounds that no run used (a cut-off run that was started over) are kept, never
        deleted."""
        aside = self.dir.with_name(time.strftime("made, kept %Y-%m-%d %H%M%S"))
        try:
            os.replace(self.dir, aside)
            log("made sounds that weren't used are kept in", aside)
        except OSError:                          # in use: they stay here, and are tried again
            log_error("putting kept sounds aside")

    def start(self, going_on, **about):
        """A new run (going_on: it picks up one that was cut off, whose sounds stay here)."""
        if self.dir.exists() and not going_on:
            if self.about().get("open") and any(self.dir.glob("*.sound.json")):
                self._aside()
            else:
                shutil.rmtree(self.dir, ignore_errors=True)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.note(open=True, **about)

    def about(self):
        return self._read(self.dir / "run.json") or {}

    def note(self, **kw):
        try:
            write_text(self.dir / "run.json", json.dumps(dict(self.about(), **kw)))
        except OSError:
            log_error("note about the run")

    def close(self, everything=True):
        """The run is finished and saved: its sounds are in the story's folder now, so these
        copies go. Any it didn't use are kept. everything=False: only a smaller job is
        finished, and the rest here still waits for "Carry on"."""
        for key in self.used:
            for f in self.dir.glob(f"{key}[_.]*"):
                try:
                    f.unlink()
                except OSError:
                    pass
        if not everything:
            return
        if any(self.dir.glob("*.sound.json")):
            self._aside()
        else:
            self.note(open=False)
            shutil.rmtree(self.dir, ignore_errors=True)

    def made(self):
        """How many of the plan's sounds are safe here."""
        return len({(self._read(f) or {}).get("cue") for f in self.dir.glob("*.sound.json")}
                   - {None})

    @staticmethod
    def _read(f):
        try:
            return json.loads(Path(f).read_text(encoding="utf8"))
        except (OSError, ValueError):
            return None

    # --- sounds
    @staticmethod
    def key(j):
        """What a sound is made from: the same again gives back the one already made."""
        return hashlib.sha1(json.dumps([
            Path(j["cands"][0]).name, len(j["cands"]), j.get("prompt"), j.get("negative"),
            round(float(j["duration"]), 2), round(float(j.get("at") or 0), 2), j.get("seed"),
            bool(j.get("shot")), bool(j.get("video")), bool(j.get("loop"))]
            ).encode("utf8")).hexdigest()[:20]

    def keep(self, key, j, cost=0.0):
        """Called the moment a sound is made. Never stops a run."""
        try:
            files = []
            for n, f in enumerate(f for f in j["cands"] if Path(f).exists()):
                mine = self.dir / f"{key}_{n}{Path(f).suffix}"
                _twin(f, mine)
                flush(mine)
                files.append([mine.name, Path(f).name, _md5(mine)])
            if files:
                write_text(self.dir / f"{key}.sound.json", json.dumps({
                    "cue": Path(j["cands"][0]).name.split("_")[0], "files": files,
                    "cost": cost, "prompt": j.get("prompt"), "at": j.get("at"),
                    "made": time.time()}))
                self.used.add(key)
        except Exception:
            log_error("putting a made sound away")

    def give_back(self, key, j):
        """Puts an already made sound where the run expects it. Returns what it cost, or None
        when it isn't here (or was damaged by the crash)."""
        r = self._read(self.dir / f"{key}.sound.json")
        if not r or not r.get("files"):
            return None
        try:
            for mine, _, md5 in r["files"]:
                if _md5(self.dir / mine) != md5:
                    log("a kept sound was damaged, it is made again:", r.get("prompt"))
                    return None
            folder, back = Path(j["cands"][0]).parent, []
            for mine, name, _ in r["files"]:
                _twin(self.dir / mine, folder / name)
                back.append(str(folder / name))
        except OSError:
            return None
        j["cands"][:] = back
        try:
            os.unlink(j["out"])                  # an earlier choice between the versions
        except OSError:
            pass
        self.used.add(key)
        return float(r.get("cost") or 0.0)

    def ticket(self, key, part):
        """Where a request to Fal is written down before its sound has arrived."""
        return Ticket(self.dir / f"{key}.{part}.asked.json")

    # --- Astra's verdicts (they use the ChatGPT plan)
    def _verdict(self, it):
        try:
            return self.dir / (hashlib.sha1(json.dumps(
                [it["id"], it["what"], [_md5(f) for f in it["takes"]]]).encode("utf8"))
                .hexdigest()[:20] + ".heard.json")
        except OSError:
            return None

    def judge(self, items, *args, **kw):
        """ss_judge.judge, asking only about sounds that weren't judged before the crash."""
        import ss_judge as J
        files = {it["id"]: self._verdict(it) for it in items}
        got = {i: self._read(f) for i, f in files.items() if f}
        got = {i: v for i, v in got.items() if v}

        def each(new):
            for i, v in new.items():
                try:
                    if files.get(i):
                        write_text(files[i], json.dumps(v))
                except OSError:
                    log_error("keeping a verdict")
        rest = [it for it in items if it["id"] not in got]
        new, why = J.judge(rest, *args, each=each, **kw) if rest else ({}, "")
        return dict(got, **new), why


class Ticket:
    """A request that Fal took. After a crash its sound is fetched instead of paid for again."""

    def __init__(self, path):
        self.path = path

    def load(self):
        return Kept._read(self.path)

    def save(self, sub):
        try:
            write_text(self.path, json.dumps({k: sub.get(k) for k in (
                "request_id", "status_url", "response_url", "cancel_url")}))
        except OSError:
            log_error("writing down a Fal request")
