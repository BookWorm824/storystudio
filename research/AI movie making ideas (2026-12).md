# Ideas for StoryStudio from AI movie-making research (December 2026)

Looked into what people who make movies mostly with AI struggle with in 2025–2026, and what
StoryStudio could add that it doesn't do yet. Sources are listed at the end. Some tool facts
come from review sites, not the makers, and are marked "not confirmed".

## What AI movie makers struggle with most

1. **Paying for tries that fail.** Only a small share of generated clips end up in the movie (one
   guide says 9–26%). Every guide says the same thing: get the still picture right before paying
   for video.
2. **Characters change between shots**, worst when they move. The fix is one fixed description of
   each character, used word for word in every prompt, plus picture references.
3. **The tools change almost every month.** Prompt wording that works in one video maker doesn't
   work in the next (Hailuo 2.3, Hailuo 3 / H3, Kling 3, Veo 3.1 each want different things).
4. **YouTube is cracking down on "mass-produced" AI videos**, and kids' AI channels most of all
   (channels removed in January 2026; 200+ groups wrote to YouTube in April 2026). Videos that show
   real story work and care are the safe side of this.
5. **Thumbnails**: kids' channels lost reach with shocked or strange faces; calm, clear faces did
   better (one case study, not confirmed).

## Ideas, best first

| # | Idea | What it does | Effort | Costs money? |
|---|---|---|---|---|
| 1 | **Prompts for the video maker you use** | One switch in the shot list: Hailuo 2.3, Hailuo 02, Hailuo 3 (H3), Kling 3, Veo 3.1. Every video prompt is rewritten in the way that tool understands (camera words, length, start and end pictures, how to name reference pictures). | Medium | No |
| 2 | **End picture for shots that must land somewhere** | For shots that have to finish in an exact spot (walking through a door, handing something over), it writes a prompt for the end picture too, and says which video makers can use one (Hailuo 02 can, 2.3 can't). | Small | No |
| 3 | **Tries and wording that worked** | Keeps track of every try for each shot and what was paid, and remembers the wording that gave good clips so new shot lists use it. | Medium | No |
| 4 | **YouTube upload helper** | Title, description, tags, chapters, the "made for kids" setting, and the right AI note (cartoons: a line in the description; realistic AI: tick "altered or synthetic"). Also a calm-thumbnail check. | Small | No |
| 5 | **Reference picture pack** | For each character, picks the best 3–9 pictures (front, side, back, expressions) to attach, within each tool's limit (Nano Banana 2 up to 14, Veo 3, H3 9), and names them clearly. | Small | No |
| 6 | **Song beat map** | Finds the beats and the verse/chorus parts of the Suno song on this PC, and lines up cuts in the rough cut with the beat. | Medium | No |
| 7 | **Clip clean-up before Premiere** | Finds clips with a different size or speed (frames per second) from the rest and fixes them for free on this PC. | Small | No |
| 8 | **"Too short" helper** | Lists clips that are too short for their place and suggests a free fix first (slow it a little, hold the last frame). Premiere's Generative Extend only if you choose it, since it uses Adobe credits. | Small | Only if you choose |
| 9 | **Lyrics check before Suno** | Easy words, steady syllables per line, a chorus that repeats, before spending Suno credits. | Small | No |
| 10 | **Series memory** | Characters, voices, places and colours carried from one episode to the next. | Medium | No |
| 11 | **Hailuo 3 / Kling 3 sound planner** | These new video makers can add their own sound. StoryStudio would say shot by shot whether to use it or StoryStudio's sounds. Default off: their sound can add talking or bells and choir music, which your rules don't allow. | Small | No |

Left out on purpose: a holiday or seasonal content calendar (your no-holiday rule).

## Things that changed recently and matter

- **Hailuo 3 (H3), July 2026:** clips up to 15 seconds, sharper (2K), its own sound, up to 9
  reference pictures. It can follow a song for lip sync if given the song file. This is the
  biggest change for music videos (prices not confirmed).
- **Hailuo 2.3:** 6-second clips (10 s at lower quality), no end picture. **Hailuo 02** can use a
  start and an end picture.
- **Nano Banana 2, February 2026:** up to 14 reference pictures, keeps about 5 characters the same.
- **YouTube, May 2026:** bigger AI labels, added automatically when realistic AI is detected.
  Cartoons only need a note in the description. Stricter rules for AI kids' videos look likely.
- **Premiere 27.0, November 2026:** the new AI Assistant panel spends Adobe Firefly credits without
  saying how many first. Lumetri Color panel retired. Needs Windows 11 24H2.

## Sources

- State of AI filmmaking 2026 (40+ AI filmmakers): https://www.createsagas.com/post/state-of-ai-filmmaking-2026-what-40-ai-film-leaders-told-us-may-surprise-you
- Wasted credits: https://invideo.io/faq/how-do-you-avoid-wasting-credits-on-failed-ai-video/ ,
  https://lumalabs.ai/learning-center/articles/stop-wasting-credits ,
  https://community.adobe.com/questions-404/wasted-generative-credits-on-bad-results-1479378
- Characters staying the same: https://kittl.com/blogs/ai-video-character-consistency-workflow ,
  https://www.capcut.com/create/ai-character-consistency-long-form-video-early-2026
- Hailuo: https://www.minimax.io/news/minimax-hailuo-23 ,
  https://www.minimax.io/news/minimax-hailuo-02-start-end-frames-feature-is-now-live ,
  https://minimax.io/blog/minimax-h3 , https://pixverse.ai/en/blog/minimax-h3-review
- Kling 3: https://kling.ai/quickstart/klingai-video-3-model-user-guide
- Veo 3.1: https://blog.google/technology/ai/veo-updates-flow/
- Nano Banana 2: https://blog.google/innovation-and-ai/technology/ai/nano-banana-2/
- YouTube AI labels and rules: https://blog.youtube/news-and-events/improving-ai-labels-viewers-creators/ ,
  https://support.google.com/youtube/answer/14328491 ,
  https://techcrunch.com/2026/07/20/youtube-clarifies-policies-around-ai-slop-and-upsetting-videos/ ,
  https://fortune.com/2026/04/01/ai-slop-200-organizations-letter-youtube-google/
- Kids' thumbnails: https://air.io/en/audience-growth/growing-youtube-kids-channel-4-data-backed-tactics-in-2026
- Premiere 27.0: https://community.adobe.com/announcements-727/welcome-to-adobe-premiere-27-0-1655028 ,
  https://helpx.adobe.com/premiere-pro/using/whats-new.html
