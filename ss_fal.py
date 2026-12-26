"""Sounds made by Fal.ai, on the storyteller's own Fal account (their key, their credit).

Two sound makers are used:
- Mirelo SFX watches a short clip of the movie and makes the sound effects to match what
  happens in it, so they land in step with the picture;
- ElevenLabs sound effects makes a sound from a description alone: the backgrounds (as
  smooth loops) and any effect that has to be made again from its words.

Fal runs requests in a queue: a request is sent, its status is asked for until it has
finished, then the result (a link to the sound) is fetched and downloaded. A clip of the
movie has to be on Fal's own file store before a sound maker can watch it.
"""
import http.client
import json
import re
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ss_core import NOWIN, StoryError, ffmpeg, log
from ss_safe import Later

QUEUE = os.environ.get("STORYSTUDIO_FAL_QUEUE", "https://queue.fal.run/")
REST = os.environ.get("STORYSTUDIO_FAL_REST", "https://rest.fal.ai")
CDN = os.environ.get("STORYSTUDIO_FAL_CDN", "https://v3.fal.media")

SFX_VIDEO = "mirelo-ai/sfx-v1.5/video-to-audio"       # watches a short clip
SFX_SHOT = "mirelo-ai/sfx2.0/video-to-audio"          # watches a whole shot (up to 10 min)
SFX_TEXT = "fal-ai/elevenlabs/sound-effects/v2"       # from a description
# Fal's listed prices, dollars per second of sound per version (November 2026). Only for the
# estimate shown to the user; Fal's own billing page is what counts.
PRICE = {SFX_VIDEO: 0.01, SFX_SHOT: 0.01, SFX_TEXT: 0.002}
if time.strftime("%Y-%m-%d") > "2026-12-13":          # Mirelo SFX 2.0's listed price change
    PRICE[SFX_SHOT] = 0.015
VIDEO_MAX, TEXT_MAX, SHOT_MAX = 10.0, 22.0, 600.0     # longest sound per request, seconds
# never in a shot's sound: the narration, voices and music are already in the movie
SHOT_NEGATIVE = "music, singing, humming, speech, talking, voices, narration, words"
WORKERS = 4
PATIENCE = float(os.environ.get("STORYSTUDIO_FAL_PATIENCE", "90"))    # seconds without an answer
NOT_NOW = ("StoryStudio can't reach Fal right now (is the internet on?). Nothing is lost: the "
           "sounds made so far are safe. When it's back, carry on, and only the rest is made.")


class FalError(Exception):
    """One request that didn't work (the others carry on)."""


class Shaky(FalError):
    """No answer, or not a usable one: Fal may well have taken the request, so asking for the
    same sound again could pay twice. Questions that cost nothing are simply asked again."""


class Slow(FalError):
    """Fal is still working on it after a very long time."""


class Offline(Shaky):
    """Never got as far as Fal: safe to try again."""


def _plain(status, body):
    """Problems that stop the whole run, in plain words; None for anything else."""
    low = (body or "").lower()
    if any(k in low for k in ("exhausted balance", "top up", "insufficient", "out of credit",
                              "user is locked", "payment required")) or status == 402:
        return ("Your Fal account is out of credit. Add credit at fal.ai (Dashboard, then "
                "Billing), then use “Make the missing” to finish the sounds.")
    if status in (401, 403):
        return ("Fal didn't accept your key. Open Settings (the gear at the top) and paste "
                "your Fal key again.")
    return None


KEY_SHAPE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}:[0-9a-f]{16,}",
                       re.I)


def clean_key(text):
    """The Fal key out of whatever was pasted: spaces, line breaks, quote marks, "FAL_KEY=",
    "Key ", or a whole line of text around it."""
    t = "".join(str(text or "").split())                   # no spaces or line breaks inside
    m = KEY_SHAPE.search(t)
    if m:
        return m.group(0)
    t = t.strip("\"'\u201c\u201d\u2018\u2019`<>")
    t = re.sub(r"^(?:fal_key|falkey|key|bearer|apikey|api_key)[:=]?", "", t, flags=re.I)
    return t.strip("\"'\u201c\u201d\u2018\u2019`<>")


def check_key(key):
    """Does Fal accept this key? ("ok" | "bad" | "offline", plain message). Costs nothing: it
    only asks Fal for a short-lived file-store pass, which needs a valid key."""
    if not key:
        return "bad", "Nothing was pasted."
    req = urllib.request.Request(f"{REST}/storage/auth/token?storage_type=fal-cdn-v3",
                                 data=b"{}", method="POST",
                                 headers={"Authorization": f"Key {key}", "User-Agent": "StoryStudio",
                                          "Content-Type": "application/json",
                                          "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            r.read()
        return "ok", "Fal accepted your key."
    except urllib.error.HTTPError as ex:
        body = ex.read().decode("utf8", "replace")
        if ex.code in (401, 403):
            return "bad", ("Fal says this key isn't valid. Copy it again from fal.ai (Dashboard, "
                           "then Keys): the whole key, which looks like two parts joined by a "
                           "colon, for example 1a2b3c4d-....:9f8e7d....")
        if ex.code == 402 or "balance" in body.lower():
            return "ok", "Fal accepted your key, but your Fal account has no credit yet."
        return "offline", f"Fal couldn't check the key just now ({ex.code}). It's saved; try making sounds later."
    except (urllib.error.URLError, TimeoutError, OSError):
        return "offline", ("StoryStudio couldn't reach Fal to check the key (no internet, or a "
                           "security program blocked it). It's saved anyway.")


class Fal:
    def __init__(self, key):
        self.key = (key or "").strip()
        self._cdn = None
        self._lock = threading.Lock()
        self._uploaded = {}
        self._mine = threading.local()       # .ticket: writes down this thread's requests

    # ---- plumbing -------------------------------------------------------------------
    def _send(self, method, url, body=None, headers=None, timeout=120, auth=True):
        h = {"User-Agent": "StoryStudio", "Accept": "application/json"}
        if auth:
            h["Authorization"] = f"Key {self.key}"
        data = None
        if isinstance(body, (bytes, bytearray)):
            data = bytes(body)
        elif body is not None:
            data = json.dumps(body).encode("utf8")
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        req = urllib.request.Request(url, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as ex:
            text = ex.read().decode("utf8", "replace")
            stop = _plain(ex.code, text)
            if stop:
                raise StoryError(stop)
            kind = Shaky if ex.code in (408, 425, 429) or ex.code >= 500 else FalError
            raise kind(f"{ex.code}: {text[:300]}")
        except urllib.error.URLError as ex:
            late = isinstance(ex.reason, TimeoutError)
            raise (Shaky if late else Offline)(f"couldn't reach Fal: {ex}")
        except (TimeoutError, OSError, http.client.HTTPException) as ex:
            raise Shaky(f"Fal stopped answering: {ex}")

    def _patient(self, ask, cancel=None, only=Shaky):
        """Asks again for a while when the internet or Fal drops out for a moment. Raises
        Later when it doesn't come back."""
        t0, wait = time.time(), 1.0
        while True:
            try:
                return ask()
            except only as ex:
                if time.time() - t0 > PATIENCE:
                    log("Fal can't be reached:", ex)
                    raise Later(NOT_NOW)
                log("asking Fal again:", ex)
            end = time.time() + wait
            while time.time() < end:
                if cancel and cancel():
                    raise StoryError("Stopped.")
                time.sleep(0.1)
            wait = min(10.0, wait * 1.6)

    def _json(self, method, url, body=None, **kw):
        status, raw = self._send(method, url, body, **kw)
        try:
            return json.loads(raw.decode("utf8") or "{}")
        except ValueError:
            raise Shaky(f"Fal sent something unexpected ({status})")

    # ---- putting a clip where Fal can watch it ---------------------------------------
    def upload(self, path, content_type="video/mp4"):
        """A link to this file on Fal's file store (each file is sent once per run)."""
        path = str(path)
        with self._lock:
            if path in self._uploaded:
                return self._uploaded[path]
        data = Path(path).read_bytes()
        name = Path(path).name
        url = None
        try:                                        # Fal's own file store
            with self._lock:
                if not self._cdn or self._cdn[2] < time.time():
                    t = self._json("POST", f"{REST}/storage/auth/token?storage_type=fal-cdn-v3",
                                   {})
                    self._cdn = (t.get("token_type") or "Bearer", t["token"],
                                 time.time() + 240, (t.get("base_url") or CDN).rstrip("/"))
                kind, token, _, base = self._cdn
            r = self._json("POST", f"{base}/files/upload", data, auth=False, timeout=300,
                           headers={"Authorization": f"{kind} {token}",
                                    "Content-Type": content_type, "X-Fal-File-Name": name})
            url = r.get("access_url")
        except Offline:
            raise
        except (FalError, KeyError) as ex:
            log("fal file store said no, trying the other way:", ex)
        if not url:                                 # the older way in
            r = self._json("POST", f"{REST}/storage/upload/initiate?storage_type=gcs",
                           {"file_name": name, "content_type": content_type})
            self._send("PUT", r["upload_url"], data, auth=False, timeout=300,
                       headers={"Content-Type": content_type})
            url = r["file_url"]
        with self._lock:
            self._uploaded[path] = url
        return url

    # ---- one request, start to finish ------------------------------------------------
    def run(self, endpoint, payload, cancel=None, timeout=900):
        ticket = None
        if getattr(self._mine, "ticket", None):
            self._mine.part += 1
            ticket = self._mine.ticket(self._mine.part)
        sub = ticket.load() if ticket else None
        if sub and sub.get("status_url") and sub.get("response_url"):
            try:                                 # asked for (and paid) before a crash
                return self._wait(sub, cancel, timeout)
            except (Shaky, Slow):                # not gone, only no answer: never paid again
                raise
            except FalError as ex:
                log("an earlier Fal request is gone, asking again:", ex)
            except Later:
                raise
            except StoryError as ex:
                if str(ex) == "Stopped.":
                    raise
        if callable(payload):                    # (the clip is only sent when it is needed)
            payload = self._patient(payload, cancel)
        sub = self._patient(lambda: self._json("POST", QUEUE + endpoint, payload), cancel,
                            only=Offline)
        if not sub.get("status_url") or not sub.get("response_url"):
            raise FalError(f"Fal didn't take the request: {str(sub)[:200]}")
        if ticket:
            ticket.save(sub)
        return self._wait(sub, cancel, timeout)

    def _wait(self, sub, cancel, timeout):
        status_url, result_url = sub["status_url"], sub["response_url"]
        t0, wait = time.time(), 0.8
        while True:
            if cancel and cancel():
                try:
                    self._send("PUT", sub.get("cancel_url") or (result_url + "/cancel"))
                except (FalError, StoryError):
                    pass
                raise StoryError("Stopped.")
            st = self._patient(lambda: self._json("GET", status_url), cancel)
            if st.get("status") == "COMPLETED":
                if st.get("error"):
                    raise FalError(f"{st.get('error_type', '')} {st['error']}"[:300])
                break
            if time.time() - t0 > timeout:
                raise Slow("Fal took too long")
            time.sleep(wait)
            wait = min(3.0, wait * 1.3)
        return self._patient(lambda: self._json("GET", result_url), cancel)

    def fetch(self, url, dest):
        """Download a result and save it as an ordinary WAV file."""
        _, raw = self._patient(lambda: self._send("GET", url, auth=False, timeout=300))
        tmp = Path(str(dest) + ".part")
        tmp.write_bytes(raw)
        r = subprocess.run([ffmpeg(), "-y", "-v", "error", "-i", str(tmp), "-vn", "-ar", "48000",
                            "-ac", "2", "-c:a", "pcm_f32le", "-f", "wav", str(dest)],
                           capture_output=True, **NOWIN)
        try:
            tmp.unlink()
        except OSError:
            pass
        if r.returncode != 0 or not Path(dest).exists():
            raise FalError("the sound Fal sent couldn't be read")
        return str(dest)

    # ---- the two sound makers ---------------------------------------------------------
    def from_video(self, clip, prompt, duration, dests, cancel=None):
        """Sound effects made by watching `clip`. Saves one take per path in dests (at
        least two are made: that is the fewest Mirelo gives). Returns seconds billed."""
        duration = max(1.0, min(VIDEO_MAX, float(duration)))
        n = max(2, min(8, len(dests)))
        res = self.run(SFX_VIDEO, lambda: {
            "video_url": self.upload(clip), "text_prompt": prompt,
            "duration": round(duration, 2), "num_samples": n}, cancel)
        audio = res.get("audio") or []
        if isinstance(audio, dict):
            audio = [audio]
        if not audio:
            raise FalError("no sound came back")
        for a, dest in zip(audio, dests):
            self.fetch(a["url"], dest)
        return duration * n

    def from_shot(self, clip, prompt, duration, dests, negative="", cancel=None):
        """The sound of a whole shot, made by watching all of it, so every sound in it is
        timed by the sound maker itself and lines up with the picture. One version per path
        in dests (1 to 4). Returns seconds billed."""
        duration = max(1.0, min(SHOT_MAX, float(duration)))
        n = max(1, min(4, len(dests)))
        payload = {"duration": round(duration, 2),
                   "num_samples": n, "preserve_speech": False, "upload_audio_format": "wav",
                   "negative_prompt": negative or SHOT_NEGATIVE}
        if prompt:
            payload["text_prompt"] = prompt[:500]
        res = self.run(SFX_SHOT, lambda: dict(payload, video_url=self.upload(clip)), cancel,
                       timeout=1800)
        audio = res.get("audio") or []
        if isinstance(audio, dict):
            audio = [audio]
        if not audio:
            raise FalError("no sound came back")
        for a, dest in zip(audio, dests):
            self.fetch(a["url"], dest)
        return duration * min(n, len(audio))

    def from_text(self, prompt, duration, dest, loop=False, cancel=None):
        """A sound made from its description. Returns seconds billed."""
        duration = max(0.5, min(TEXT_MAX, float(duration)))
        res = self.run(SFX_TEXT, {"text": prompt, "duration_seconds": round(duration, 1),
                                  "prompt_influence": 0.4 if loop else 0.5,
                                  "loop": bool(loop)}, cancel)
        audio = res.get("audio") or {}
        if isinstance(audio, list):
            audio = audio[0] if audio else {}
        if not audio.get("url"):
            raise FalError("no sound came back")
        self.fetch(audio["url"], dest)
        return duration


def run_jobs(jobs, key, progress=None, cancel=None, each=None, ticket=None):
    """jobs: the same dicts the on-PC sound AI takes ({video, duration, prompt, cands, out,
    loop}). A job with a video is made by watching it; one without is made from its
    description. each(index, dollars): called the moment a sound is there. ticket(index, part):
    where to write a request down. Returns ({index: error text}, {"seconds": {endpoint: seconds}, "cost": $})."""
    if not jobs:
        return {}, {"seconds": {}, "cost": 0.0}
    fal = Fal(key)
    for j in jobs:                                   # never reuse an old file by mistake
        for f in [j["out"]] + list(j.get("cands") or []):
            try:
                Path(f).unlink()
            except OSError:
                pass
    errors, done, used = {}, [0], {SFX_VIDEO: 0.0, SFX_SHOT: 0.0, SFX_TEXT: 0.0}
    lock = threading.Lock()
    stop = []                                        # a problem that ends the whole run

    def one(i):
        if stop or (cancel and cancel()):
            return
        j = jobs[i]
        fal._mine.ticket, fal._mine.part = (lambda p: ticket(i, p)) if ticket else None, 0
        cost = 0.0
        try:
            if j.get("shot"):
                secs = fal.from_shot(j["video"], j["prompt"], j["duration"], j["cands"],
                                     j.get("negative") or SHOT_NEGATIVE, cancel)
                with lock:
                    used[SFX_SHOT] += secs
                cost = secs * PRICE[SFX_SHOT]
            elif j.get("video"):
                if len(j["cands"]) < 2:              # Mirelo always makes at least two
                    j["cands"].append(str(Path(j["cands"][0]).with_name(
                        Path(j["cands"][0]).stem + "b.wav")))
                secs = fal.from_video(j["video"], j["prompt"], j["duration"], j["cands"],
                                      cancel)
                with lock:
                    used[SFX_VIDEO] += secs
                cost = secs * PRICE[SFX_VIDEO]
            else:
                for dest in j["cands"]:
                    secs = fal.from_text(j["prompt"], j["duration"], dest,
                                         loop=bool(j.get("loop")), cancel=cancel)
                    with lock:
                        used[SFX_TEXT] += secs
                    cost += secs * PRICE[SFX_TEXT]
            if each and Path(j["cands"][0]).exists():
                each(i, cost)
        except StoryError as ex:
            with lock:
                stop.append(ex)
        except Exception as ex:
            log("fal sound failed:", j.get("prompt", "")[:60], type(ex).__name__, ex)
            with lock:
                errors[i] = str(ex)[:200]
        with lock:
            done[0] += 1
            if progress and not stop:
                progress(done[0] / len(jobs), f"Making sounds with Fal: {done[0]} of {len(jobs)}")

    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        list(ex.map(one, range(len(jobs))))
    later = next((ex for ex in stop if isinstance(ex, Later)), None)
    if later:
        raise later
    credit_out = bool(stop) and "out of credit" in str(stop[0])
    if stop and not credit_out:
        raise StoryError(str(stop[0]))
    if cancel and cancel():
        raise StoryError("Stopped.")
    for i, j in enumerate(jobs):
        if i not in errors and not Path(j["cands"][0]).exists():
            errors[i] = "out of credit" if credit_out else "no sound came out"
    cost = sum(PRICE[k] * v for k, v in used.items())
    log("fal made sounds:", {k.split("/")[1]: round(v) for k, v in used.items()},
        f"seconds, about ${cost:.2f}; failed: {len(errors)} of {len(jobs)}"
        + ("; the Fal account ran out of credit" if credit_out else ""))
    # out of credit: what was made is kept, and the rest is offered free (it is not an error)
    return errors, {"seconds": used, "cost": cost, "credit_out": credit_out}


def estimate(seconds_synced, seconds_text, samples=2, shots=False):
    """Rough dollars for a run, from Fal's listed prices."""
    per = PRICE[SFX_SHOT if shots else SFX_VIDEO]
    return per * seconds_synced * samples + PRICE[SFX_TEXT] * seconds_text
