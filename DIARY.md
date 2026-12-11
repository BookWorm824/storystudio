# StoryStudio project diary

Every Claude session that changes StoryStudio adds an entry at the bottom (newest last), so
Claude sessions on other accounts and computers know what happened. Add entries with
`python tools/diary.py add "Title"` (see CLAUDE.md). Don't edit or reorder old entries.

## 2026-12-04 07:48 · Nitro (account 6e37) · Project diary started; where StoryStudio stands (v1.30.7) <!-- id:20261204-074811-6e37ffb6 -->
- The owner asked for a shared diary so several Claude accounts can work on StoryStudio: DIARY.md, tools/diary.py, CLAUDE.md (rules for every Claude), and a start-up hook in .claude/settings.json that shows each Claude account the entries it hasn't seen.
- Released before this: 1.30.5 (Fal key tidied and checked with Fal on paste), 1.30.6 (Settings "Check for updates" crashed on the first run after an update: ss_server.py now drops the cached ss_update/ss_core), 1.30.7 (Settings checks whether Claude is really signed in with `claude auth status` and adds a "Sign in to Claude" button; Automatic uses ChatGPT while Claude is signed out). Setup zip rebuilt at 1.30.7.
- Open: 1.30.6/1.30.7 not yet confirmed on the owner's second computer (it said "Claude isn't signed in" while Settings said ready; Use was set to Claude there). tests/check_tools.py needs a new test project (Chester is archived as a zip). The owner hit a Premiere export error (error code 6) exporting into a Google Drive "Other computers" folder: advised exporting to a local folder first; not a StoryStudio bug.

## 2026-12-04 08:04 · Nitro (account 6e37) · Diary on every message, and a to-do list page (v1.30.7) <!-- id:20261204-080404-6e377813 -->
- Owner: "everytime you do something you need to update the diary" and "a page also needs to be dedicated to our todo list - everytime I send you something, you update the todo list".
- Added TODO.md (Doing now / Waiting on you / To do (Claude) / Done), filled in from what is open. CLAUDE.md now says: on every owner message, update TODO.md, add a diary entry (even for advice), commit and push.
- .claude/settings.json: a UserPromptSubmit hook adds that reminder to every message; the start-up check (tools/diary.py check) now also prints the open to-do items.
- Tested both hooks' commands on this PC.

## 2026-12-11 01:14 · Nitro (account 9c68) · Karaoke skipped lines; type a time to show where a line goes (v1.31.0) (v1.31.0) <!-- id:20261211-011424-9c68491e -->
- Asked: "the karoke machine is consistanly skipping a line...it says its not written (it is) and then later it says something is not sung (it is)...there needs to be a way to help show it where something goes".
- Cause: the worker's drop loop left out a line that IS sung (e.g. a repeated "Jesus, I love You" sung later than where the aligner first tried it), then unsung() reported that same singing as "sung again, written only once".
- ss_karaoke_worker.py: dropped lines are put back where the speech AI hears them (window match >= 0.6, nearby positions tried, best overall score kept); typed times pin lines (alignment split into segments between anchors); a typed time that squashes 2+ lines, is out of order or past the end is ignored and reported (bad_hints).
- ss_karaoke.py: a time in front of a lyric line is a hint ("1:47 text", LRC "[00:22.52]", "0:03:49:15" timecode, .srt/.vtt files, the app's own "lyrics timing.txt" where left-out lines now show as "?:??  text"); a time on a section label goes to its first line; plainer messages that say to type a time. ss_ui.html explains it; pick_lyrics accepts .srt/.lrc/.vtt.
- Tested on the stored vocals of the owner's songs: "Jesus, I Love You" and "Tiny Brave Things" now place the skipped line correctly; 7 other recent songs unchanged; all-times, one-time and a wrong time all behave. Fresh reviewer read the diff; its main points fixed. NOT done: "3:16 for God so loved..." at a line start is read as a time; LRC lines with two times keep the first. tests/check_tools.py not run (no current test project). Not yet seen by the owner in the app.

## 2026-12-11 11:32 · Nitro (account 9c68) · Karaoke Fix the lyrics page: point and click fixes, only the lyrics video remade (v1.32.0) (v1.32.0) <!-- id:20261211-113207-9c686f6c -->
- Asked: "make the karaoke adjust more of an interactive... after it creates it I can point and click areas that needs fixed (or adjust lyrics), it will fix just that area and not have to re run the whole thing again".
- New ss_kedit.py (in version.json files): small edit.mp4 to play, numpy CTC forced alignment of one line from saved emissions (emissions.npz written by the worker; worker "mode": "emissions" makes it from vocals.wav for karaoke made by older versions), save() back into st["karaoke"] (sorted, overlaps squeezed, taken-out lines kept as left-out), remake() via ss_karaoke.make_outputs (karaoke()/karaoke_video() split into timing + _project_outputs/_video_outputs).
- ss_server.py: kedit_open / kedit_line / kedit_save; had_karaoke() offers "Fix those lyrics..." when a video/project whose last job was karaoke is opened again. ss_ui.html: Fix the lyrics page (live word fill over the video, timeline strip, line list, move earlier/later, It starts here, Line it up again, change words, take out, put back, add a line, undo, drafts in localStorage, space bar plays).
- Tested in a test copy (STORYSTUDIO_HOME + STORYSTUDIO_NO_WINDOW) on a test video of the owner's "Jesus, I Love You" song: re-lined line matches the full run exactly (0.02 s); every button; save remade the video in ~30 s and the frame shows the changed words; reopening an older karaoke got ready in 38 s. Fresh reviewer: crash on long lines (int8 backtrack) and 5 smaller issues, all fixed and re-tested.
- NOT tested: the Premiere-project path of the remake (no test project; same code as before, split out), and the owner hasn't used the page yet.
