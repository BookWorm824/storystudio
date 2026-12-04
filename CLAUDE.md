# StoryStudio: notes for every Claude working here

This folder is **StoryStudio** (an AI editing helper for Premiere stories, movies and music
videos). The CleanView brief in the folder above does not apply here.

Several Claude accounts, on more than one computer, work on this project. They don't share
memory, so they share **DIARY.md** (what was done) and **TODO.md** (what is left) instead.

## Every message: to-do list and diary (the owner's rule)

Every time the owner sends a message, before you finish your reply:

1. **Update TODO.md**: add what they asked (in their words, plainly), move anything finished to
   **Done** with the date (and version), keep **Waiting on you** current with exactly what they
   need to do or decide, and keep **To do (Claude)** current with what's left for Claude.
2. **Add a DIARY.md entry** for what you did, even if it was only an answer, advice or a
   diagnosis (see below).
3. Commit TODO.md and DIARY.md (with any code change) and push, so other computers get them.

A reminder of this is added to every message by a hook in `.claude/settings.json`.

## The diary (details)

1. **At the start**: new diary entries are shown to you by themselves (a start-up hook runs
   `python tools/diary.py check`, which also does `git pull --ff-only`). If you didn't see a
   "PROJECT DIARY" or "Project diary" note, run that command yourself before working. Read what
   is new; it may change what you do (a fix already made, a release already out, a decision the
   owner made). You don't need to read the whole diary; `python tools/diary.py last 10` shows
   recent entries again.
2. **For every message you handle**, add one entry, then commit DIARY.md with your work and push:

   ```
   python tools/diary.py add "Short title" <<'EOF'
   - What was asked (in the owner's words when it matters).
   - What changed, in which files, and the version released.
   - What was tested, and what was NOT tested or is still open.
   - Anything the next Claude must know: decisions, things to avoid, what the owner is waiting for.
   EOF
   ```

   Keep it to a few lines.
3. Never edit or reorder old entries; only add at the bottom.
4. **This repository is public.** Never put keys, passwords, email addresses, or people's
   personal details in the diary (say "their sister", not a name).
5. `python tools/diary.py name "Laptop, second Claude"` sets how this Claude account is named
   in new entries (otherwise the computer's name).

## How StoryStudio is built and released

- The owner is not a programmer. All words in the app are plain, short and everyday.
- Installed app: `%USERPROFILE%\StoryStudio\app`, its Python: `%USERPROFILE%\StoryStudio\venv\Scripts\python.exe`.
- Installed copies update themselves from this repo (`ss_update.py`, `StoryStudio.pyw` read
  `version.json`). A release: bump `version` in `version.json` (and its `notes`), list every new
  app file in `"files"` (flat names, no folders), commit as `BookWorm824`, push to `main`, then
  check `https://raw.githubusercontent.com/BookWorm824/storystudio/main/version.json` shows it.
  New pip packages are installed at runtime when first needed and added to `installer/install.ps1`.
- `StoryStudio-Setup.zip` (not committed) is rebuilt from `installer/` plus the app files under
  `StoryStudio-Setup/app/` for new installs.
- Batch fixes into one tested release; each update restarts the app while the owner works.
- Before releasing: run `tests/check_tools.py` (end-to-end on a copy of a real project, with
  stand-in AI and Fal; it needs a current test project) and, for any changed AI answer form,
  `tests/check_chatgpt.py`. For a big change, have a fresh reviewer read the diff.
- Edit code with the editor tools or a patch script, not long shell heredocs (they mangle
  backslashes).

## Rules the owner set

- Never change the owner's original Premiere project: every tool writes a copy, and a copy they
  saved in Premiere is never written over. Every tool starts from the project as last saved.
- Never add or remove their things silently: report and ask. Running a tool twice changes nothing.
- Every part must work with ChatGPT instead of Claude, and without CleanView or CleanListen.
- Never spend Fal credit or change files unless they chose it. Never type or copy their keys.
- The app's Claude model: never default to Fable.
- Content: no religious symbols; God or Jesus only as a warm light, never a figure; no holiday
  imagery or festive music (no bells, chimes, glockenspiel, choir, organ); a wholesome family
  channel. God and Jesus (and He/Him for God) are always capitalized in lyrics.
- Characters never speak in sound plans ("sounds", not dialogue).
