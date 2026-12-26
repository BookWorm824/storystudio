# StoryStudio to-do list

Kept up to date by every Claude: each time the owner sends a message, Claude adds what was
asked, moves what got done, and notes what is waiting on the owner. Newest at the top of each
section. (This page is public on GitHub: no keys, emails or names.)

## Doing now

- (nothing in progress)

## Waiting on you

- **Sounds safe from a crash (1.40.0):** press "Update now". There is nothing to switch on. If the
  computer goes down while sounds are being made, open StoryStudio again and press **Carry on**
  at the top of the start page. Tell Claude if it ever says something that doesn't match what
  you had.
- **ChatGPT credits:** Claude's tests on 2026-12-25 used up the last of your ChatGPT credits.
  Astra can't listen until your ChatGPT plan resets or you add credits in ChatGPT. Until then
  StoryStudio still works: it stops at the list of sounds and says Astra couldn't check them.
- **Astra leads the sounds (1.39.0):** press "Update now". When ChatGPT works again, run **Add
  sound effects** on your next story and leave **Go straight to my movie** on. For a story that
  already has its sounds, open its sounds page and press **Have Astra check them**. If Astra
  takes out a sound you like, switch it back on: it then stays. Tell Claude if Astra is too
  strict or lets wrong sounds through, with the time in the story.

- **Fix the audio with Astra always listening (1.38.0):** press "Update now". Open **The Fluffy
  Cloud** project you use for Fix the audio (the "(with sound)" copy, not the "audio fixed" one),
  go to **Fix the audio**, switch on **Also clean up voices and dip the music** (that is what
  evens out the music), and press the button. It takes about 4 to 6 minutes for a 5-minute
  story. Then listen in Premiere and tell Claude if any place is still too loud or too quiet,
  with the time.
- **Fluffy Cloud, sounds that don't fit:** Astra hears four sounds as running water that should be
  something else: the cloud's wink (1:41), the sun's glow (3:37), the cloud's little hop (4:06)
  and the sun's smile (4:14). Listen to them; to replace one, make it again on the sounds page
  (this uses Fal credit) or switch it off.
- **Listen to the mix** is now at the top of the sounds page, above "Put them in my movie" (it
  was hidden by a mistake of Claude's in 1.37.0).
- **Old School House, "no sound effects" and "my music track is gone":** when Astra listened
  to that mix it could hear the music all the way through, but 57 of the 136 effects were
  faint or couldn't be heard under the narration and music, which fits what you heard. The
  music is still in both copies, on the same track, as seven pieces named "The Mystery of
  the Old Schoolhouse (StoryStudio part 1 to 7)". If the music track looks empty or silent
  in Premiere, tell Claude what you see there.
- **Karaoke, Come All Ye Faithful (1.36.0):** press "Update now", open the video again and press
  **Make karaoke** with the same lyrics (the second time on the same song is quick). In Claude's
  test every chorus line now shows where it is sung. After the last chorus, quieter voices sing
  "O come, let us adore Him, Christ the Lord" once more (3:20 to 3:33): StoryStudio shows those
  two lines too and lists them under **spots to check**; **Take it out** removes one with a
  click if you don't want it on screen. If a line ever lights up far too slowly again, click it
  on the Fix the lyrics page and press **More lines are sung here…**. Tell Claude how it comes
  out, and whether those quiet voices at the end are really there.
- **Old School House, sounds after the crash:** the sounds are in **The Mystery of the Old
  School House (with sound).prproj**, sequence **rough cut v9** (all 158, levels set). Tell
  Claude how they sound, and whether the computer crashes again while StoryStudio is choosing
  the best take of each sound (that is where it went down).
- **Karaoke, better at finding every line (1.35.0):** press "Update now", then make the karaoke
  for **Sleigh Ride** again (it left out seven "Ring-a-ling" lines before; in Claude's test it
  now shows every one). If the finished page says **spots to check**, press **Check them…**:
  each spot has Play and a one-click fix. Tell Claude if a line is still missing or a spot is
  wrong. A second try on the same song is now much quicker.
- **New features (1.34.0):** press "Update now". In a shot list, choose your **Video maker** at
  the top (Hailuo 2.3, Hailuo 02, Hailuo 3, Kling 3 or Veo 3.1); for makers that can use an end
  picture, press **Find shots that need an end picture**. When a video is finished, open the
  **YouTube upload helper** (in the shot list, or under Share for a Premiere project). Tell
  Claude how the prompts, end pictures and YouTube details come out. (You use Hailuo 2.3, and
  Hailuo 02 for end frames: 1.34.1 marks those shots for you.)
- **New menu (1.33.0):** press "Update now" and try the menu on the left; say if anything is hard
  to find or missing.

- **Karaoke fix-it page (1.32.0):** press "Update now". After making karaoke, press **Fix the
  lyrics…** on the finished page (or, for a song made before, open the video or project again
  and press **Fix those lyrics…** on the karaoke page). Play, click a line that's off, fix it,
  then **Save and make the lyrics video**. Tell Claude what's awkward or missing. Also check
  "Jesus, I love You" now shows at 3:42 (1.31.0). (asked 2026-12-11)
- **Second computer, Claude sign-in:** close and reopen StoryStudio so it updates to 1.30.7.
  Then in Settings either click **Sign in to Claude**, or set **Use** to Automatic or ChatGPT.
  Tell Claude if it still says "Claude isn't signed in". (asked 2026-11-27)
- **Premiere export error (error code 6):** export to a normal folder on the PC (Desktop or
  Videos), then copy the video into Google Drive. If it still fails at 0:32 to 0:34, try
  Software Encoding. Tell Claude how it went. (asked 2026-11-27)
- **Your sister's StoryStudio:** if it still looks old or the buttons do nothing, she needs the
  new setup zip (it keeps her settings). (2026-11-27)
- **New test project:** Chester is archived, so the end-to-end checks need another finished
  Premiere project to test on. Say which one Claude may use (it only ever works on a copy).

## To do (Claude)

- StoryStudio should keep its own folder small: clear its working files when a job is finished
  (the decoded audio of every clip is the biggest part, about 14 GB now), and give a
  "Free up space" button in Settings that shows what can go and how big it is. Never the
  sounds, the settings or anything in a project's folder.
- Find out why the computer went down while the best takes were being chosen (the graphics card
  reported an error there). For now StoryStudio skips that step when it carries on after a crash.
- Confirm 1.30.6 (Check for updates) and 1.30.7 (Claude sign-in) work on the second computer,
  once you report back.
- Point `tests/check_tools.py` at the new test project once you choose one.
- Karaoke, smaller things the review found (not urgent): a line starting with a Bible verse
  number like "3:16 for God so loved…" is read as a typed time; an LRC line with two times
  keeps only the first.

## Done

- 2026-12-26 (1.40.0): "make it so a crash can't lose my sounds". Every sound is kept safe the
  moment it is made, and each request to Fal is written down, so a sound Fal was still working on
  is picked up instead of paid for again. After a crash, a power cut or lost internet the start
  page and the project show how many sounds are safe, with **Carry on**. A new run started
  instead puts the old sounds aside and never deletes them.
- 2026-12-25 (1.39.0): "the sound machine is still clunky", "Astra needs to have the main part in
  the sound effects and sound levels", "if she says a sound effect doesn't sound right then it
  needs removed or rerun". Astra now hears every made sound beside its picture and keeps the
  better version; wrong ones are made again (within the spending limit) or switched off; then it
  sets the levels, and the Premiere copy is made in the same run. Fix the audio takes wrong
  StoryStudio sounds out of the copy, or makes them again if that is switched on. Pressing Stop
  no longer loses sounds that were already made. The buttons on the sounds page no longer run
  off the edge of a small window.

- 2026-12-25 (1.38.0): "the sound levels are still all over the place....is astra set to always
  listen?", "in fix audio, astra should always be included", "I can't even find Listen to the
  mix". Astra now always listens as part of Fix the audio and makes the clear changes itself (in
  the copy only, each one listed). Measured on a copy of Fluffy Cloud: the voices were already
  even; the jumps came from the music's own loud and soft parts, some made sounds ending in a
  loud pop, and wind and sky backgrounds that were nearly all deep rumble. All three are fixed.
  Files that Windows won't open for a moment are tried again instead of skipped. The Listen
  button shows straight away.
- 2026-12-25 (1.37.0): "the sound is not working well for keeping level good..can you add in
  astra to be able to aid in watching the video and getting the sound effets lined up and the
  volume on narration, sound effects, and music levels right". New on the sounds page: **Have
  ChatGPT listen to the mix**. GPT-6.3 Astra hears the whole mix beside stills of the shots and
  suggests which sounds to turn up or down (and the music and backgrounds); nothing changes
  until you press the button. Tried on the Old School House mix. Lining sounds up by ear did
  not work in testing (it missed sounds placed 2 seconds late), so it only offers, unticked,
  to move a character sound that lands on a spoken line.
- 2026-12-25: the StoryStudio folder was 58 GB ("is there anything that can be deleted"). You
  said "Delete all 27 GB": Claude deleted the unused sound AI for this PC (12.9 GB; Fal makes
  your sounds, and it downloads again by itself if ever used) and StoryStudio's working files
  for Grace & Jasper, Chester and the Clean Up Song (14.6 GB; those projects had moved, and
  their sounds are in each project's own folder). 27.6 GB freed; the folder is now 30.5 GB.
  Nothing in any project folder was touched.
- 2026-12-25: 1.36.0: "the karaoke line up tool does not work well... take a look at the Come All
  Ye Faithful karaoke video... it does not give the option to allow for more words" (and: "it
  isn't sung more though", which was right: the last chorus is sung as written). Cause: the
  choir is hard for the letter listening to hear, and quieter, clearer voices repeat two lines
  after the last chorus, so the tool put two chorus lines on those and stretched one line over
  two. Now the second listening is used to put every line where it is sung; the Fix the lyrics
  page has **More lines are sung here…** (list everything sung in a stretch and it lines them
  up); a line that takes much longer than the same words elsewhere is marked to check.
- 2026-12-19: "it was almost done making the sounds and then the computer crashed! $25 worth of
  sound effects lost! please find the last one and put them in the video and fix the sound
  levels": all 158 sounds were still on the disk. Claude finished the job from them (no new Fal
  spending), set the levels and wrote them into the "with sound" copy, sequence rough cut v9.
- 2026-12-19: 1.35.1: "I just did a story but it didn't put the sound effects in my movie even
  though it generated all the sounds". Cause: the project has five sequences and StoryStudio
  chose the one named like the project, which holds only the intro, a logo and the narration.
  Now it opens the sequence with the shots, lists each sequence's shot count, asks "Is this the
  right sequence?" when the chosen one has almost no picture, and no longer leaves out planned
  sounds where there is no picture.
- 2026-12-17: 1.35.0: "improve the program" (Claude looked at the log and saved songs to see what
  goes wrong): karaoke keeps lines it can hear (Sleigh Ride lost 7, Let It Snow 2), shows a line
  each time it's sung even when it's written once, puts back short lines like "I", lines up
  hyphenated words part by part, and is much quicker on a second try with the same song. The
  finished page says how many **spots to check**, and the fix-it page lists them with Play and
  "Put lyrics here…". When the internet drops during a job, StoryStudio waits and tries again
  instead of stopping.

- 2026-12-12: 1.34.1: "I use Hailuo 2.3 mostly, unless I need an end frame then it's 2.0":
  Hailuo 2.3 lists offer end pictures, and those shots say "make this shot in Hailuo 02".

- 2026-12-12: 1.34.0: "Your top three": prompts for the video maker you use (Hailuo 2.3 / 02 /
  3, Kling 3, Veo 3.1), end pictures for shots that must finish in an exact spot, and a YouTube
  upload helper (titles, description with chapters and lyrics, tags, made-for-kids and AI
  settings, thumbnail check).

- 2026-12-12: 1.33.0: "improve navigation": a menu on the left with every tool for the open
  video, recent projects and shot lists, a "you are here" trail, and tools that open on their
  own instead of at the bottom of a long page. Research on AI movie-making features written up
  (`research/AI movie making ideas (2026-12).md`).

- 2026-12-11: 1.32.0: karaoke "Fix the lyrics" page: point and click a line to move it, change
  its words or line it up again; only the lyrics video is made again (asked: "make the karaoke
  adjust more interactive... point and click areas that need fixing... not re-run the whole
  thing").
- 2026-12-11: 1.31.0: karaoke no longer skips a line it hears sung elsewhere (it puts it back
  where it's sung), and you can type a time in front of any line to show where it goes (also
  works with the lyrics timing list, .srt, .lrc and .vtt files).
- 2026-12-04: To-do list page (this page), and every Claude now updates it and the diary on
  every message.
- 2026-12-04: Project diary (DIARY.md), shown to each Claude account when it starts.
- 2026-11-27: 1.30.7: Settings shows whether Claude is really signed in, with a "Sign in to
  Claude" button; Automatic uses ChatGPT while Claude is signed out.
- 2026-11-27: 1.30.6: "Check for updates" no longer says "Something went wrong" after an update.
- 2026-11-27: 1.30.5: Fal key is tidied, checked with Fal when pasted, and the result shown.
