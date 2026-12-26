"""ChatGPT inside StoryStudio, through OpenAI's Codex program on this PC.

For people who don't have Claude. Codex is OpenAI's own program: signed in with a ChatGPT
account it uses that ChatGPT plan (no API key, nothing extra to pay). StoryStudio runs it in
an empty folder with read-only access, so it only answers questions; pictures (stills of the
movie) are attached as images. Same interface as ss_claude.ask.
"""
import copy
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from ss_core import APP_DATA, NOWIN, NoConnection, StoryError, log, net_trouble

_models = {}


def chosen_model():
    """The ChatGPT model picked in Settings ("" = the account's own default)."""
    from ss_core import load_settings
    return str(load_settings().get("chatgpt_model") or "").strip()


def model():
    """The model name handed to Codex ("" = leave it to the account's default)."""
    return os.environ.get("STORYSTUDIO_CHATGPT_MODEL") or chosen_model()


def models():
    """Every model this ChatGPT account offers, asked from the Codex program itself, so the
    list is always the current one: [{"id", "name", "note"}], best first. Empty when Codex
    isn't installed or doesn't answer."""
    if _models.get("list"):
        return _models["list"]
    exe = find()
    if not exe:
        return []
    try:
        r = subprocess.run([exe, "debug", "models"], capture_output=True, text=True,
                           encoding="utf8", errors="replace", timeout=30, env=_env(), **NOWIN)
        out = [{"id": m["slug"], "name": m.get("display_name") or m["slug"],
                "note": (m.get("description") or "").strip(),
                "hears": "audio" in (m.get("input_modalities") or [])}
               for m in json.loads(r.stdout).get("models", [])
               if m.get("slug") and m.get("visibility", "list") == "list"]
    except Exception as ex:
        log("chatgpt model list failed:", type(ex).__name__, ex)
        out = []
    if out:
        _models["list"] = out
    return out


def hearing_model():
    """A model on this ChatGPT account that can hear sound, "" when there is none: the one
    chosen in Settings when it can hear, otherwise the best one that can (GPT-6.3 Astra was the
    first). Asked from Codex itself, so a newer one is picked up without an update."""
    can = [m["id"] for m in models() if m.get("hears")]
    mine = model()
    return mine if mine in can else (can[0] if can else "")


def model_label(m=None):
    m = chosen_model() if m is None else m
    if not m:
        return "your ChatGPT default"
    return next((x["name"] for x in _models.get("list") or [] if x["id"] == m), m)
CONSOLE = 0x00000010                                          # CREATE_NEW_CONSOLE


_store = {}


def _store_codex():
    """codex.exe inside the Codex desktop app from the Microsoft Store. Its folder name
    changes with every app update, so ask Windows where the app is (once per run)."""
    if "exe" in _store:
        return _store["exe"]
    _store["exe"] = None
    if os.name != "nt":
        return None
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "(Get-AppxPackage -Name 'OpenAI.Codex' | Sort-Object Version "
                            "-Descending | Select-Object -First 1).InstallLocation"],
                           capture_output=True, text=True, timeout=30, **NOWIN)
        loc = (r.stdout or "").strip()
        if loc:
            p = Path(loc) / "app" / "resources" / "codex.exe"
            if p.exists():
                _store["exe"] = str(p)
    except Exception:
        pass
    return _store["exe"]


def find():
    exe = os.environ.get("STORYSTUDIO_CODEX") or shutil.which("codex")
    if exe:
        return exe
    la = Path(os.environ.get("LOCALAPPDATA", ""))
    ad = Path(os.environ.get("APPDATA", ""))
    for p in (la / "Programs" / "OpenAI" / "Codex" / "bin" / "codex.exe",
              la / "Microsoft" / "WinGet" / "Links" / "codex.exe",
              ad / "npm" / "codex.cmd",
              Path.home() / ".local" / "bin" / "codex"):
        if str(p) not in (".", "") and p.exists():
            return str(p)
    return _store_codex()


def _env():
    env = dict(os.environ)
    for k in ("OPENAI_API_KEY", "CODEX_API_KEY"):     # always the ChatGPT plan, never a paid key
        env.pop(k, None)
    return env


def install(progress=None):
    """OpenAI's own installer (per-user, no admin rights)."""
    say = progress or (lambda f, m: None)
    if os.name != "nt":
        raise StoryError("Install Codex from chatgpt.com/codex, then try again.")
    say(0.1, "Installing Codex, OpenAI's program that lets StoryStudio talk to ChatGPT…")
    env = dict(os.environ, CODEX_NON_INTERACTIVE="1")
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                        "irm https://chatgpt.com/codex/install.ps1 | iex"],
                       capture_output=True, text=True, timeout=900, env=env, **NOWIN)
    if not find():
        log("codex install failed", (r.stderr or r.stdout)[-800:])
        raise StoryError("Codex didn't install. Check the internet connection and try again.")
    say(1.0, "Codex is installed.")


def signed_in():
    exe = find()
    if not exe:
        return False
    try:
        r = subprocess.run([exe, "login", "status"], capture_output=True, text=True,
                           timeout=30, env=_env(), **NOWIN)
    except Exception:
        return False
    out = (r.stdout + r.stderr).lower()
    return r.returncode == 0 and "not logged in" not in out


def open_sign_in():
    """A small window where Codex opens the ChatGPT sign-in page in the browser."""
    exe = find()
    if not exe:
        raise StoryError("Codex isn't installed yet.")
    if os.name == "nt":
        # one plain command line for cmd: a list would have Python escape the quotes round the
        # program path as \" and cmd then can't find it (the window just flashed shut)
        subprocess.Popen("cmd /c \"title Sign in to ChatGPT & echo Sign in with your "
                         "ChatGPT account in the web page that opens. & echo When it says you "
                         "are signed in, close this window and go back to StoryStudio. & echo."
                         f" & \"{exe}\" login & pause\"", env=_env(),
                         creationflags=CONSOLE)
    else:
        subprocess.Popen([exe, "login"], env=_env())


def status():
    if not find():
        return "missing"
    return "ready" if signed_in() else "signed_out"


def strict(schema):
    """OpenAI's structured output wants every field required and no extra fields."""
    s = copy.deepcopy(schema)

    def fix(node):
        if isinstance(node, dict):
            if node.get("type") == "object" and "properties" in node:
                node["required"] = list(node["properties"])
                node["additionalProperties"] = False
            for v in node.values():
                fix(v)
        elif isinstance(node, list):
            for v in node:
                fix(v)
    fix(s)
    return s


def ask(prompt, schema, system=None, images=None, timeout=1200, audio=None, use_model=None):
    """One request to ChatGPT; returns the structured answer (a dict).
    images: [(label, path_to_jpg), ...], attached in that order.
    audio: a sound file for a model that can hear (use_model: hearing_model()). It is put in
    an otherwise empty folder as "sound.mp3" and the model loads it into its own hearing.
    Several sounds: a dict {"name.mp3": file}, each put there under its name."""
    exe = find()
    if not exe:
        raise StoryError("ChatGPT isn't set up yet. Open Settings in StoryStudio to set it up.")
    work = APP_DATA / "chatgpt"
    work.mkdir(parents=True, exist_ok=True)
    empty = work / "empty"                      # nothing in here for it to look at
    empty.mkdir(exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=work))
    sf, of = tmp / "schema.json", tmp / "answer.json"
    sf.write_text(json.dumps(strict(schema)), encoding="utf8")
    if audio and not isinstance(audio, dict):
        audio = {"sound.mp3": audio}
    full = ((system + "\n\n") if system else "") + prompt + (
        ("\n\nThe sound is the file sound.mp3 in this folder. Load it into your own audio input "
         "and listen to it yourself. " if len(audio) == 1 else
         f"\n\nThe sounds are the files {', '.join(audio)} in this folder. Load every one of "
         "them into your own audio input and listen to each yourself. ") + "Don't measure or transcribe it with code or other programs, "
        "don't open any other file and don't search the web. Answer only from what you hear, "
        "the text and the attached pictures." if audio else
        "\n\nAnswer only from what is given here (the text and the attached pictures). Don't "
        "run any commands, open files or search the web.")
    hear = None
    if audio:                                   # the only thing in the folder it works in
        # an ordinary folder: Codex reads files as a locked-down user, which is refused inside
        # a folder made by mkdtemp (Windows makes those for this user alone)
        hear = empty = work / ("listen-" + tmp.name)
        empty.mkdir()
        for name, path in audio.items():
            shutil.copyfile(path, empty / name)
    use_model = use_model or model()
    common = ["--skip-git-repo-check", "--output-schema", str(sf), "-o", str(of), "--json"]
    if images:
        full = ("The pictures attached are, in order: " +
                "; ".join(f"{k + 1}) {label}" for k, (label, _) in enumerate(images)) +
                ".\n\n" + full)
        for _, path in images:
            common.append(f"--image={path}")       # one per flag, so nothing after is swallowed
    if use_model:
        common += ["-m", use_model]
    cmd = [exe, "exec", "-s", "read-only", "-C", str(empty), "--color", "never", *common,
           "--ephemeral", "-"]
    try:
        r = subprocess.run(cmd, input=full, capture_output=True, text=True, encoding="utf8",
                           errors="replace", timeout=timeout, cwd=str(empty), env=_env(),
                           **NOWIN)
    except subprocess.TimeoutExpired:
        shutil.rmtree(tmp, ignore_errors=True)
        raise StoryError("ChatGPT took too long to answer. Please try again.")
    finally:
        if hear:
            shutil.rmtree(hear, ignore_errors=True)
    errs = []
    for line in (r.stdout or "").splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") in ("error", "turn.failed"):
            errs.append(str(ev.get("message") or (ev.get("error") or {}).get("message") or ""))
    try:
        answer = json.loads(of.read_text("utf8"))
    except (OSError, ValueError):
        answer = None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if not isinstance(answer, dict):
        msg = (" ".join(errs) or r.stderr or r.stdout or "")[-600:]
        low = msg.lower()
        log("chatgpt failed:", msg)
        if any(k in low for k in ("not logged in", "login", "unauthorized", "401", "sign in")):
            raise StoryError("ChatGPT isn't signed in. Open Settings in StoryStudio and sign "
                             "in, then try again.")
        if "out of credits" in low or "add credits" in low:
            raise StoryError("Your ChatGPT usage limit is reached: ChatGPT says your account is "
                             "out of credits. It works again when your plan resets or you add "
                             "credits in ChatGPT.")
        if any(k in low for k in ("usage limit", "rate limit", "limit reached", "quota", "429")):
            raise StoryError("You've reached your ChatGPT usage limit for now. It resets after "
                             "a while.")
        if audio and "model" in low and any(
                k in low for k in ("not supported", "does not exist", "not found", "invalid",
                                   "unsupported", "not available", "access")):
            raise StoryError(f"ChatGPT couldn't use its model that can hear "
                             f"({model_label(use_model)}). It may not be part of your plan.")
        if model() and "model" in low and any(
                k in low for k in ("not supported", "does not exist", "not found", "invalid",
                                   "unsupported", "not available", "access")):
            raise StoryError(f"ChatGPT couldn't use the model chosen in Settings "
                             f"({model_label()}). It may not be part of your plan. Open "
                             "Settings (the gear at the top) and pick another model.")
        if net_trouble(" ".join(errs) or r.stderr or ""):   # not the AI's own words
            raise NoConnection("ChatGPT couldn't be reached. Check the internet connection and "
                               "try again.")
        raise StoryError("ChatGPT couldn't answer this time. Please try again.")
    return answer
