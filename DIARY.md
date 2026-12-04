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
