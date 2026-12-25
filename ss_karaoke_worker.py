"""Times every word of a song's lyrics to the singing.

Run by StoryStudio:  python ss_karaoke_worker.py job.json
job.json: {"models_dir": ..., "audio": song wav (any rate), "words": ["THERE'S", "A", ...],
           "out": result json path}
1. Demucs separates the singing voice from the music (much more reliable timing).
2. A speech model (wav2vec2) hears letters in the voice, and the lyrics are lined up with it
   by forced alignment: every word gets a start and end time.
Prints JSON lines: {"event": "loading"|"separating"|"aligning"|"done"|"fatal", ...}
"""
import json
import os
import subprocess
import sys
from pathlib import Path


def say(**kw):
    print(json.dumps(kw), flush=True)


def main():
    spec = json.loads(Path(sys.argv[1]).read_text(encoding="utf8"))
    home = Path(spec["models_dir"])
    os.environ.setdefault("HF_HOME", str(home / "hf"))
    os.environ.setdefault("TORCH_HOME", str(home / "torch"))
    import numpy as np
    import torch
    ffmpeg = spec["ffmpeg"]
    device = "cuda" if torch.cuda.is_available() and torch.cuda.mem_get_info()[0] > 2.5 * 2 ** 30 \
        else "cpu"

    def load(path, rate, ch):
        r = subprocess.run([ffmpeg, "-v", "error", "-i", path, "-ac", str(ch), "-ar", str(rate),
                            "-f", "f32le", "-"], capture_output=True)
        a = np.frombuffer(r.stdout[: len(r.stdout) // (4 * ch) * 4 * ch], dtype=np.float32)
        return a.reshape(-1, ch)

    # the same song as last time (only the lyrics changed): the voice, the letters and the words
    # heard in it are still good, so only the lining up is done again
    reuse = spec.get("reuse") or {}
    em = None
    if reuse:
        try:
            z = np.load(reuse["em"])
            em = torch.from_numpy(z["em"].astype(np.float32))
            frame_sec, blank, sep = float(z["frame_sec"]), int(z["blank"]), int(z["sep"])
            sep = None if sep < 0 else sep
            vocab = json.loads(str(z["vocab"]))
            reuse = dict(reuse, words=json.loads(Path(reuse["heard"]).read_text(encoding="utf8")))
            say(event="aligning")
        except Exception as ex:
            say(event="note", text=f"couldn't reuse the earlier run: {ex}"[:200])
            em, reuse = None, {}

    # 1. the singing voice on its own
    vocals16, separated = None, False
    if reuse:
        pass
    elif spec.get("mode") == "emissions":     # the fix-it page: only the letters heard
        vocals16 = load(spec["vocals"], 16000, 1)[:, 0]
    else:
        say(event="separating", device=device)
        try:
            from demucs.apply import apply_model
            from demucs.pretrained import get_model
            model = get_model("htdemucs").to(device).eval()
            import random
            random.seed(0)                           # demucs shifts the song by a random bit:
            torch.manual_seed(0)                     # the same song now gives the same result
            mix = load(spec["audio"], model.samplerate, 2)
            wav = torch.from_numpy(mix.T.copy()).float()
            ref = wav.mean(0)
            wav = (wav - ref.mean()) / (ref.std() + 1e-8)
            with torch.no_grad():
                src = apply_model(model, wav[None].to(device), device=device, split=True,
                                  overlap=0.25, progress=False)[0]
            src = src * (ref.std() + 1e-8) + ref.mean()
            v = src[model.sources.index("vocals")].mean(0).cpu().numpy()
            # to 16 kHz for the speech model
            n = int(len(v) * 16000 / model.samplerate)
            vocals16 = np.interp(np.linspace(0, len(v) - 1, n), np.arange(len(v)), v).astype(np.float32)
            separated = True
            del model, src
            if device == "cuda":
                torch.cuda.empty_cache()
        except Exception as ex:
            say(event="note", text=f"voice separation skipped: {type(ex).__name__}: {ex}"[:300])
            vocals16 = load(spec["audio"], 16000, 1)[:, 0]
    if em is None:
        if spec.get("vocals_out"):
            import soundfile as sf
            sf.write(spec["vocals_out"], vocals16, 16000)

        # 2. letters heard in the voice, every 20 ms
        say(event="aligning")
        from transformers import Wav2Vec2ForCTC, Wav2Vec2Processor
        name = "facebook/wav2vec2-large-960h-lv60-self"
        proc = Wav2Vec2Processor.from_pretrained(name)
        asr = Wav2Vec2ForCTC.from_pretrained(name).to(device).eval()
        R = 16000
        chunk, ctx = 30 * R, 1 * R
        ems = []
        pos = 0
        x = vocals16 / (np.abs(vocals16).max() + 1e-6) * 0.9
        while pos < len(x):
            a0, a1 = max(0, pos - ctx), min(len(x), pos + chunk + ctx)
            inp = proc(x[a0:a1], sampling_rate=R, return_tensors="pt").input_values.to(device)
            with torch.no_grad():
                lg = torch.log_softmax(asr(inp).logits[0].float(), dim=-1).cpu()
            fps = lg.shape[0] / ((a1 - a0) / R)
            s = int(round((pos - a0) / R * fps))
            e = s + int(round(min(chunk, len(x) - pos) / R * fps))
            ems.append(lg[s:e])
            pos += chunk
        em = torch.cat(ems)                           # (frames, vocab)
        frame_sec = len(x) / R / em.shape[0]

        # 3. line the lyrics up with what was heard
        vocab = proc.tokenizer.get_vocab()
        blank = vocab.get("<pad>", 0)
        sep = vocab.get("|")
        if spec.get("em_out"):                        # kept for lining up one line again later
            try:
                np.savez_compressed(spec["em_out"], em=em.numpy().astype(np.float16),
                                    frame_sec=np.float64(frame_sec), blank=np.int64(blank),
                                    sep=np.int64(-1 if sep is None else sep),
                                    vocab=np.array(json.dumps(vocab)))
            except Exception as ex:                   # only the fix-it page needs it
                say(event="note", text=f"emissions not saved: {ex}"[:200])
    if spec.get("mode") == "emissions":
        say(event="done")
        return
    import torchaudio.functional as F
    # a word written with hyphens ("RING-A-LING") is sung as several little words: lined up
    # part by part, with a word gap between the parts, but timed and shown as one word
    tokens = [[[vocab[c] for c in part if c in vocab and c != "|"]
               for part in w.upper().split("-")] for w in spec["words"]]
    tokens = [[p for p in parts if p] for parts in tokens]
    sizes = spec.get("lines") or [len(spec["words"])]
    starts = [sum(sizes[:i]) for i in range(len(sizes))]
    text_of = [tuple(spec["words"][starts[i]:starts[i] + sizes[i]]) for i in range(len(sizes))]

    # times the user typed in front of lines ("1:47 Jesus, I love You"), and times found while
    # running (a left-out line heard later): that line starts there
    hints = list(spec.get("hints") or [])
    song_end = em.shape[0] * frame_sec - 0.5
    hints += [None] * (len(sizes) - len(hints))
    found_at = {}
    LEAD = 0.5                     # a typed time can be a little late: start looking just before

    def hint_of(li):
        return found_at.get(li, hints[li])

    def anchors(seq):
        """(position, seconds) of the lines in seq that have a time, in order: a time earlier
        than the one before it is ignored, and a line repeated later only counts once."""
        out, last, used = [], -1.0, set()
        for p, li in enumerate(seq):
            h = hint_of(li)
            if h is None or li in used or h < last + 0.5 or h > song_end:
                continue
            out.append((p, h))
            last = h
            used.add(li)
        return out

    def align_part(seq, p0, p1, f0, f1):
        targets, owner = [], []
        for pos in range(p0, p1):
            li = seq[pos]
            for k in range(sizes[li]):
                for t in tokens[starts[li] + k]:
                    if targets and sep is not None:
                        targets.append(sep)
                        owner.append(None)
                    targets += t
                    owner += [(pos, k)] * len(t)
        if not targets:
            return {}
        need = len(targets) + sum(1 for a, b in zip(targets, targets[1:]) if a == b)
        if f1 - f0 <= need:
            return None                          # too little time for these words
        tg = torch.tensor([targets], dtype=torch.int32)
        ali, scores = F.forced_align(em[None, f0:f1], tg, blank=blank)
        spans = F.merge_tokens(ali[0], scores[0].exp(), blank=blank)
        path[0][f0:f1] = ali[0]
        got = {}
        for sp, o in zip(spans, owner):
            if o is None:
                continue
            w = got.setdefault(o, {"start": sp.start + f0, "end": sp.end + f0, "score": []})
            w["start"] = min(w["start"], sp.start + f0)
            w["end"] = max(w["end"], sp.end + f0)
            w["score"].append(float(sp.score))
        return got

    # Letters the speech model clearly hears (sure of one letter at that moment). A line that is
    # really sung there "explains" many of them: its own letters land on them. A line that
    # isn't sung, or a copy written once too often, explains almost none. This is the evidence
    # for keeping a doubtful line and for adding a line where it's heard again.
    top = em.max(dim=1)
    clear = (top.indices != blank) & (top.values > -0.7)          # more than half sure
    if sep is not None:
        clear &= top.indices != sep
    heard_letter = top.indices
    path = [torch.full((em.shape[0],), blank, dtype=torch.long)]  # the last align()'s letters

    def explained():
        """How many clearly heard letters the last align() put the same letter on."""
        return int(((path[0] == heard_letter) & clear).sum())

    def n_letters(li):
        return sum(len(t) for w in range(starts[li], starts[li] + sizes[li]) for t in tokens[w])

    def is_sung(with_n, without_n, lines):
        """These lines explain enough clearly heard letters to count as sung."""
        return with_n - without_n >= sum(max(4, 0.25 * n_letters(li)) for li in lines)

    def align(seq):
        """Forced alignment of these lyric lines (original line numbers, repeats allowed) over
        the whole song; lines with a time start near it. Returns {(position, word in line):
        {start, end, score[]}} in frames."""
        anc = anchors(seq)
        total = em.shape[0]
        while True:
            cuts = [(0, 0)] + [(p, min(total, max(0, int((h - LEAD) / frame_sec))))
                               for p, h in anc] + [(len(seq), total)]
            got, short = {}, None
            path[0] = torch.full((total,), blank, dtype=torch.long)
            for i, ((p0, f0), (p1, f1)) in enumerate(zip(cuts, cuts[1:])):
                if p1 <= p0:
                    continue
                part = align_part(seq, p0, p1, f0, f1)
                if part is None:
                    short = i
                    break
                got.update(part)
            if short is None:
                return got
            if not anc:
                return {}
            # not enough time between two times: forget the later one (or the last)
            anc = anc[:min(short, len(anc) - 1)] + anc[min(short, len(anc) - 1) + 1:]

    def span(got, pos, seq):
        ws = [got[(pos, k)] for k in range(sizes[seq[pos]]) if (pos, k) in got]
        if not ws:
            return None
        return (min(w["start"] for w in ws) * frame_sec, max(w["end"] for w in ws) * frame_sec,
                ws)

    # what the speech model hears in the voice: used to find singing that has no lyrics
    heard, heard_words = [], []
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        if reuse:
            heard_words = reuse["words"]
        else:
            import ss_media as M
            heard_words = sorted(M.transcribe_raw(vocals16), key=lambda w: w["s"])
            if spec.get("heard_out") and separated:      # a later run can start from here
                Path(spec["heard_out"]).write_text(json.dumps(heard_words, default=float),
                                                   encoding="utf8")
        heard = [(w["s"] + w["e"]) / 2 for w in heard_words]
    except Exception as ex:
        say(event="note", text=f"listening check skipped: {type(ex).__name__}: {ex}"[:300])

    def covered(got, seq):
        """(start, end) of every lyric word, in seconds; no word stretches past ~1.2 s (a
        hyphenated one: that long for each of its parts)."""
        return sorted((w["start"] * frame_sec,
                       min(w["end"], w["start"] + int(1.2 / frame_sec) * max(
                           1, len(tokens[starts[seq[p]] + k]))) * frame_sec)
                      for (p, k), w in got.items())

    def unexplained(got, seq):
        """How many heard words have no lyric word on them: singing with no lyrics. Word by
        word, and no word may stretch past ~1.2 s, so lyrics spread thin over a section
        that's really sung twice don't count as covering it."""
        spans = covered(got, seq)
        n, j = 0, 0
        for t in heard:
            while j < len(spans) and spans[j][1] + 0.45 < t:
                j += 1
            if not any(a - 0.45 <= t <= b + 0.45 for a, b in spans[j:j + 4]):
                n += 1
        return n

    def repeated_blocks(seq):
        """The longest runs of lyric lines that appear more than once (the chorus): the
        sections a singer might repeat more times than they're written."""
        keys = [text_of[li] for li in seq]
        n = len(seq)
        for size in range(min(14, n // 2), 1, -1):
            found = {}
            for i in range(n - size + 1):
                b = tuple(keys[i:i + size])
                if b in found or len(set(b)) < 2:
                    continue
                occ, j = [], 0
                while j <= n - size:
                    if tuple(keys[j:j + size]) == b:
                        occ.append(j)
                        j += size
                    else:
                        j += 1
                if len(occ) >= 2:
                    found[b] = occ
            if found:
                return [(size, occ) for occ in found.values()]
        return []

    seq = [i for i in range(len(sizes)) if sizes[i] > 0]
    added = []                     # [(position, how many lines)] of repeats that were added
    got = align(seq)

    def weight(li, n=None):
        """How many words' worth of singing a line is: each extra part of a hyphenated word
        counts as half a word."""
        ws = range(starts[li], starts[li] + sizes[li])
        extra = sum(max(0, len(tokens[w]) - 1) for w in ws if tokens[w])
        return (sum(1 for w in ws if tokens[w]) if n is None else n) + 0.5 * extra

    def crammed(got, seq):
        """Lines squashed into far less time than singing them takes (under 0.2 s a word)."""
        out = []
        for p in range(len(seq)):
            s = span(got, p, seq)
            if not s or (s[1] - s[0]) / weight(seq[p], len(s[2])) < 0.2:
                out.append(p)
        return out

    # a typed time that doesn't fit (the lines before it can't fit in before it, or the line
    # can't fit after it) squashes its neighbours: forget that time and say so
    bad_hints = []
    for _ in range(8):
        anc = anchors(seq)
        cr = crammed(got, seq) if anc else []
        if not cr:
            break
        p = cr[0]
        after = next((a for a in anc if a[0] > p), None)
        before = next((a for a in reversed(anc) if a[0] <= p), None)
        best = None
        for a in (after, before):
            if a is None:
                continue
            li = seq[a[0]]
            keep, hints[li] = hints[li], None
            g = align(seq)
            hints[li] = keep
            n = len(crammed(g, seq)) if g else len(seq)
            if n <= len(cr) - 2 and (best is None or n < best[0]):
                best = (n, li, g)
        if not best:
            break
        _, li, got = best
        hints[li] = None
        bad_hints.append(li)
        say(event="note", text=f"the time typed for line {li + 1} doesn't fit; ignored")
    def low_lines(got, seq):
        """Lines the aligner is unsure of (score under 0.5)."""
        n = 0
        for p in range(len(seq)):
            s = span(got, p, seq)
            sc = [x for w in s[2] for x in w["score"]] if s else []
            if not sc or sum(sc) / len(sc) < 0.5:
                n += 1
        return n

    timed_lines = sum(1 for h in hints if h is not None)
    if heard and timed_lines < len(seq) / 2:
        base = unexplained(got, seq)
        base_cost = base + 3 * low_lines(got, seq)
        say(event="debug", text=f"as written: unheard {base}, cost {base_cost}")
        for _ in range(3):
            best = None
            for size, occ in repeated_blocks(seq):
                for j in occ:                    # try the repeat after each place it's sung
                    end = j + size
                    cand = seq[:end] + seq[j:end] + seq[end:]
                    g = align(cand)
                    if not g:
                        continue
                    u = unexplained(g, cand)
                    unsure = low_lines(g, cand)
                    cost = u + 3 * unsure        # a repeat in the wrong place leaves lines unsure
                    say(event="debug", text=f"repeat {size} lines after {end}: unheard {u}, "
                                            f"unsure lines {unsure}, cost {cost}")
                    if best is None or cost < best[5]:
                        best = (u, cand, g, end, size, cost)
            if not best or best[5] > base_cost - max(4, 0.2 * base_cost):
                break                            # adding a repeat doesn't explain the singing
            say(event="note", text=f"added a repeated section ({best[4]} lines): heard "
                                   f"{base} words without lyrics, now {best[0]}")
            base, seq, got, base_cost = best[0], best[1], best[2], best[5]
            added.append((best[3], best[4]))

    # lines that are written but not sung there get squeezed into a gap, where the aligner is
    # unsure of them (score far below the ~0.9+ of sung lines). Take out the least sure line,
    # line up the rest again, and repeat, so one mismatch can't throw off the song.
    def song_pace(got, seq):
        """Seconds a letter takes in this song, from the lines the aligner is sure of (the
        middle one), or None when there are too few to tell."""
        paces = []
        for p in range(len(seq)):
            s = span(got, p, seq)
            sc = [x for w in s[2] for x in w["score"]] if s else []
            n = n_letters(seq[p])
            if sc and n >= 6 and sum(sc) / len(sc) >= 0.6:
                paces.append((s[1] - s[0]) / n)
        return sorted(paces)[len(paces) // 2] if len(paces) >= 4 else None

    pace = song_pace(got, seq)
    say(event="debug", text=f"song pace {pace} s a letter")

    clone_of, again = {}, []       # copies of lines sung more times than they're written
    n_written = len(sizes)

    def copy_of(li):
        idx = len(sizes)
        sizes.append(sizes[li])
        starts.append(starts[li])
        text_of.append(text_of[li])
        hints.append(None)
        clone_of[idx] = clone_of.get(li, li)
        return idx

    dropped = []
    sure = [False] * len(seq)      # doubtful lines shown to be sung: never asked again
    budget = [max(1, min(12, len(seq) // 3 + 1)), 40]     # lines to leave out, lines to test
    while budget[0] > 0 and budget[1] > 0:
        def line_score(p):
            s = span(got, p, seq)
            sc = [x for w in s[2] for x in w["score"]] if s else []
            return sum(sc) / len(sc) if sc else 0.0

        def squeezed(p):
            """Crammed into far less time than singing it takes (under 0.2 s a word). A line
            sung with different words still fills its own time, so it isn't squeezed."""
            s = span(got, p, seq)
            return not s or (s[1] - s[0]) / weight(seq[p], len(s[2])) < 0.2

        def repeat_nearby(p):
            """The same words as a line close by (a chorus or line written out once too
            often): both copies share the singing of one, so each is only half sure, and
            each is rushed: it gets much less time than the song's own pace gives a line
            that long. (A line really sung again and again keeps its pace, however unsure
            the aligner is of its words.)"""
            near = seq[max(0, p - 3):p] + seq[p + 1:p + 4]
            if not any(text_of[q] == text_of[seq[p]] for q in near):
                return False
            s = span(got, p, seq)
            return pace is None or not s or s[1] - s[0] < 0.6 * n_letters(seq[p]) * pace
        pinned = {p for p, _ in anchors(seq)}
        doubtful = sorted((line_score(p), p) for p in range(len(seq))
                          if p not in pinned and not sure[p] and
                          (squeezed(p) or (repeat_nearby(p) and line_score(p) < 0.55)))
        worst, wp = doubtful[0] if doubtful else (1.0, None)
        if worst >= 0.6 or len(seq) <= 2:
            break
        budget[1] -= 1
        align(seq)
        with_n = explained()
        without = seq[:wp] + seq[wp + 1:]
        g = align(without)
        if not squeezed(wp) and is_sung(with_n, explained(), [seq[wp]]):
            sure[wp] = True                      # the singing is there: it stays
            say(event="debug", text=f"line {seq[wp] + 1} is unsure but heard there "
                                    f"({with_n - explained()} letters): kept")
            continue
        budget[0] -= 1
        dropped.append(seq[wp])
        say(event="debug", text=f"line {seq[wp] + 1} explains {with_n - explained()} of "
                                f"{n_letters(seq[wp])} letters, squeezed {squeezed(wp)}")
        say(event="note", text=f"line {seq[wp] + 1} doesn't seem to be sung there; left out")
        seq, got, sure = without, g, sure[:wp] + sure[wp + 1:]

    import difflib
    import re as _re

    def letters(s):
        return _re.sub(r"[^A-Z]", "", s.upper())

    lyric_letters = [letters(w) for w in spec["words"]]
    # the parts of hyphenated words too: "ring" is heard, "Ring-a-ling" is written
    lyric_parts = [[letters(x) for x in w.split("-") if letters(x)] for w in spec["words"]]

    def alike(a, b):
        return bool(a and b) and (a == b or difflib.SequenceMatcher(None, a, b).ratio() >= 0.6)

    def parts_of(li):
        return [x for w in range(starts[li], starts[li] + sizes[li]) for x in lyric_parts[w]]

    def heard_line(li, a, b):
        """Each time the speech model heard line li between a and b (seconds): the words it
        heard, in a list. It hears choirs and soft voices that the letter model can't, so this
        is the second opinion on a line that looks stretched over two singings."""
        ps = parts_of(li)
        L = "".join(ps)
        H = [(letters(w["t"]), w) for w, t in zip(heard_words, heard)
             if a - 0.3 <= t <= b + 0.3]
        H = [h for h in H if h[0]]
        out, i = [], 0
        while len(L) >= 6 and i < len(H):
            best = None
            for m in range(max(1, len(ps) - 2), len(ps) + 3):
                if i + m > len(H):
                    break
                r = difflib.SequenceMatcher(None, L, "".join(h for h, _ in H[i:i + m]),
                                            autojunk=False).ratio()
                if best is None or r > best[0]:
                    best = (r, m)
            if best and best[0] >= 0.75:
                out.append([w for _, w in H[i:i + best[1]]])
                i += best[1]
            else:
                i += 1
        return out

    heard_whole = {}

    def whole_lines_heard():
        """Every time the speech model heard a whole written line, anywhere in the song:
        [[its words]], in order of time. (Worked out once: it doesn't depend on the lining
        up.)"""
        if "all" not in heard_whole:
            out, seen = [], set()
            for li in range(n_written):
                if not sizes[li] or text_of[li] in seen or len("".join(parts_of(li))) < 8:
                    continue
                seen.add(text_of[li])
                out += heard_line(li, 0.0, 1e9)
            heard_whole["all"] = sorted(out, key=lambda ws: ws[0]["s"])
        return heard_whole["all"]

    # A line sung twice in a row but written once: the one copy stretches over both. It then
    # takes about twice as long as the same line does elsewhere in the song, and has about
    # twice the letters heard in it (or the speech model heard the line twice in it: a choir
    # leaves the letter model few clear letters). It gets a second copy, kept only when both
    # copies then look like the line does elsewhere (as long, with as many letters heard, or
    # heard there by the speech model).
    def clear_in(sp):
        return int(clear[int(sp[0] / frame_sec):int(sp[1] / frame_sec) + 1].sum())

    no_split = set()
    for _ in range(10):
        info = []
        for p in range(len(seq)):
            sp = span(got, p, seq)
            info.append((sp[1] - sp[0], clear_in(sp)) if sp else None)
        best = None
        for p in range(len(seq)):
            n = n_letters(seq[p])
            if not info[p] or n < 6 or p in no_split:
                continue
            sib = [info[q] for q in range(len(seq)) if q != p and info[q] and
                   text_of[seq[q]] == text_of[seq[p]] and
                   (pace is None or info[q][0] >= 0.5 * n * pace)]
            if not sib:
                continue
            ref_d = min(x[0] for x in sib)           # the quickest unhurried copy
            ref_c = sorted(x[1] for x in sib)[len(sib) // 2]
            d, c = info[p]
            if d >= 1.7 * ref_d and d - ref_d >= 1.0 and \
                    (best is None or d / ref_d > best[0]) and \
                    (c >= 1.6 * max(2, ref_c) or
                     len(heard_line(seq[p], *span(got, p, seq)[:2])) >= 2):
                best = (d / ref_d, p, ref_d, ref_c)
        if not best:
            break
        _, p, ref_d, ref_c = best
        a = b = p                                    # the run of this same line around it
        while a > 0 and text_of[seq[a - 1]] == text_of[seq[p]]:
            a -= 1
        while b + 1 < len(seq) and text_of[seq[b + 1]] == text_of[seq[p]]:
            b += 1
        long = [q for q in range(a, b + 1) if info[q] and info[q][0] >= 1.7 * ref_d]
        # one more copy; or, when two neighbours are both stretched (written twice, sung four
        # times), all the copies they need at once
        need = sum(max(1, int(info[q][0] / ref_d) - 1) for q in long)
        done = False
        for k in sorted({1, min(need, 4), min(need + 1, 4)}):
            cand = seq[:p + 1] + [len(sizes) + i for i in range(k)] + seq[p + 1:]
            for _ in range(k):
                orig = copy_of(seq[p])
            orig = clone_of[len(sizes) - 1]
            g = align(cand)
            run = [span(g, q, cand) for q in range(a, b + 1 + k)] if g else []
            new = run[p - a:p - a + 1 + k]
            # the speech model heard this line in each of the new places
            said = bool(g) and all(sp and heard_line(orig, sp[0], sp[1]) for sp in new)
            good = bool(g) and all(sp and sp[1] - sp[0] >= 0.5 * ref_d for sp in run) and \
                (said or all(clear_in(sp) >= max(2, 0.25 * ref_c) for sp in run)) and \
                sum(1 for sp in run if sp[1] - sp[0] >= 1.7 * ref_d) < len(long) and \
                len(crammed(g, cand)) <= len(crammed(got, seq))
            def match_in(sp):                        # clearly heard letters the line's own
                f0, f1 = int(sp[0] / frame_sec), int(sp[1] / frame_sec) + 1     # letters sit on
                return int(((path[0][f0:f1] == heard_letter[f0:f1]) & clear[f0:f1]).sum())
            # ...and the copies are the words sung there: a line stretched over OTHER words (a
            # verse missing from the lyrics) has plenty of letters heard in it, but not its own
            good = good and (said or all(match_in(sp) >= 0.45 * clear_in(sp) for sp in run
                                         if clear_in(sp) >= 8 and sp[1] - sp[0] < 1.7 * ref_d))
            say(event="debug", text=f"line {orig + 1} takes {info[p][0]:.1f} s ({ref_d:.1f} s "
                                    f"elsewhere): {k} more of it fits {good}, heard there {said}: "
                                    f"{[sp and (round(sp[0], 1), round(sp[1], 1)) for sp in run]}")
            if good:
                seq, got, done = cand, g, True
                no_split = {q + k if q > p else q for q in no_split}
                again.append({"at": round(new[1][0], 2), "line": orig, "lines": k})
                say(event="note", text=f"line {orig + 1} is sung again at "
                                       f"{round(new[1][0], 1)} s; put there too")
                break
        if not done:
            no_split.add(p)

    # singing that doesn't match the lyrics shown there, and isn't anywhere in the lyrics
    # (a verse that wasn't pasted): the lyrics around it get stretched over it, so the words
    # light up at the wrong time. Found by comparing what the speech model heard with the
    # lyric shown at that moment; then that stretch is kept free of lyrics and they're lined
    # up again, kept only if it agrees better with what was heard everywhere else.
    def heard_vs_shown(got, seq):
        """For each heard word: True = a lyric word like it is shown there, False = not,
        None = too short to judge."""
        shown = sorted((w["start"] * frame_sec, w["end"] * frame_sec, part)
                       for (p, k), w in got.items()
                       for part in {lyric_letters[starts[seq[p]] + k],
                                    *lyric_parts[starts[seq[p]] + k]})
        out = []
        for hw, t in zip(heard_words, heard):
            h = letters(hw["t"])
            if len(h) < 3:
                out.append(None)
                continue
            near = [l for a, b, l in shown if a - 0.4 <= t <= b + 0.4]
            out.append(any(alike(h, l) for l in near))
        return out

    def in_lyrics(words):
        """How well these heard words match some stretch of the lyrics (0-1)."""
        H = [letters(w["t"]) for w in words if len(letters(w["t"])) >= 2]
        if not H:
            return 1.0
        best = 0.0
        L = [x for parts in lyric_parts for x in parts]
        for i in range(0, max(1, len(L) - len(H) + 1)):
            r = difflib.SequenceMatcher(None, H, L[i:i + len(H) + 3], autojunk=False).ratio()
            best = max(best, r)
        return best

    def unknown_spans(got, seq):
        """Runs of heard words that mostly don't match the lyrics shown with them, and don't
        match any part of the lyrics either: [(start, end, words)]."""
        return [(a, b, ws) for a, b, ws, r in wrong_runs(got, seq) if r < 0.5]

    def wrong_runs(got, seq):
        """Runs of heard words that mostly don't match the lyrics shown with them:
        [(start, end, words, how well they match some other part of the lyrics, 0-1)]."""
        flags = heard_vs_shown(got, seq)
        runs, cur = [], []
        for w, f in zip(heard_words, flags):
            if cur and w["s"] - cur[-1][0]["e"] > 2.5:
                runs.append(cur)
                cur = []
            if f is False or (cur and f is None):
                cur.append((w, f))
            elif f is True and cur:
                bad = sum(1 for _, x in cur if x is False)
                good = sum(1 for _, x in cur if x is True) + 1
                if good / (bad + good) > 0.35:
                    runs.append(cur)
                    cur = []
                else:
                    cur.append((w, f))
        if cur:
            runs.append(cur)
        out = []
        for r in runs:
            while r and r[-1][1] is not False:
                r = r[:-1]
            ws = [w for w, _ in r]
            if sum(1 for _, x in r if x is False) >= 4 and ws and ws[-1]["e"] - ws[0]["s"] >= 2.0:
                out.append((ws[0]["s"], ws[-1]["e"], ws, in_lyrics(ws)))
        return out

    unknown, wrong_there = [], []
    if heard_words:
        found = unknown_spans(got, seq)
        if found:
            masked = em.clone()
            for a, b, _ in found:
                f0, f1 = max(0, int((a - 0.3) / frame_sec)), int((b + 0.3) / frame_sec) + 1
                masked[f0:f1] = -1e4
                masked[f0:f1, blank] = 0.0
            inside = lambda t: any(a - 0.3 <= t <= b + 0.3 for a, b, _ in found)

            def wrong(g):
                return sum(1 for f, t in zip(heard_vs_shown(g, seq), heard)
                           if f is False and not inside(t))
            before = wrong(got)
            keep_em, em = em, masked
            g2 = align(seq)
            after = wrong(g2) if g2 else before + 1
            say(event="note", text=f"singing not in the lyrics at "
                                   f"{[(round(a, 1), round(b, 1)) for a, b, _ in found]}: "
                                   f"mismatched words elsewhere {before} -> {after}")
            if g2 and after <= before - 3:
                got = g2
                unknown = found
            else:
                # keeping the lyrics off it doesn't help the rest, but when the lines shown
                # there are stretched far past the song's pace (pulled over words that aren't
                # theirs), it's still worth telling her: likely a verse missing from the lyrics
                for a, b, ws in found:
                    over = 0.0
                    for p in range(len(seq)):
                        sp = span(got, p, seq)
                        if sp and sp[0] < b and sp[1] > a and pace and \
                                sp[1] - sp[0] >= 1.7 * max(1.0, n_letters(seq[p]) * pace):
                            over += min(b, sp[1]) - max(a, sp[0])
                    if over >= 0.5 * (b - a):
                        wrong_there.append((a, b, ws))
            em = keep_em

    def unsung(got):
        """Stretches of singing with no lyric word on them (an extra verse that wasn't pasted,
        a spoken bit): what was heard there, so the user can add it."""
        spans = covered(got, seq)
        free = [w for w, t in zip(heard_words, heard)
                if not any(a - 0.45 <= t <= b + 0.45 for a, b in spans)]
        groups = []
        for w in free:
            if groups and w["s"] - groups[-1][-1]["e"] < 2.5:
                groups[-1].append(w)
            else:
                groups.append([w])
        spans_out = [{"start": round(a, 2), "end": round(b, 2), "kind": "new",
                      "heard": " ".join(x["t"] for x in ws)[:200]}
                     for a, b, ws in unknown + wrong_there]
        for g in groups:
            if len(g) >= 4 and g[-1]["e"] - g[0]["s"] >= 2.0 and not any(
                    x["start"] - 1 <= g[0]["s"] <= x["end"] + 1 for x in spans_out):
                # words that ARE in the lyrics, sung again here: written once, sung twice
                spans_out.append({"start": round(g[0]["s"], 2), "end": round(g[-1]["e"], 2),
                                  "kind": "again" if in_lyrics(g) >= 0.5 else "new",
                                  "heard": " ".join(
                                      x["t"] for x in heard_words
                                      if g[0]["s"] - 0.05 <= x["s"] <= g[-1]["e"])[:200]})
        # a whole line of the lyrics heard where no lyrics are showing, however short it is
        # ("Christ the Lord!" sung once more than it's written)
        free_ids = {id(w) for w in free}
        for ws in whole_lines_heard():
            n_free = sum(1 for w in ws if id(w) in free_ids)
            if len(ws) >= 2 and n_free >= max(2, 0.6 * len(ws)) and not any(
                    x["start"] - 1 <= ws[0]["s"] <= x["end"] + 1 or
                    ws[0]["s"] <= x["start"] <= ws[-1]["e"] for x in spans_out):
                spans_out.append({"start": round(ws[0]["s"], 2), "end": round(ws[-1]["e"], 2),
                                  "kind": "again", "heard": " ".join(x["t"] for x in ws)[:200]})
        return sorted(spans_out, key=lambda x: x["start"])

    put_back = []
    keep_em = em
    if unknown:                                  # keep singing that isn't in the lyrics free
        em = em.clone()                          # while lines are put back and added below
        for a, b, _ in unknown:
            f0, f1 = max(0, int((a - 0.3) / frame_sec)), int((b + 0.3) / frame_sec) + 1
            em[f0:f1] = -1e4
            em[f0:f1, blank] = 0.0
    if dropped and heard_words:
        for li in list(dropped):
            want = letters(" ".join(spec["words"][starts[li]:starts[li] + sizes[li]]))
            if len(want) < 4:
                continue
            n_sung = sum(len(lyric_parts[w]) for w in range(starts[li], starts[li] + sizes[li]))
            for u in unsung(got):
                if u["start"] < 0.0:
                    continue
                # the next line may have taken the end of it: look a little past the end too
                inside = [x for x in heard_words if u["start"] - 0.05 <= x["s"] <= u["end"] + 3]
                h = letters(" ".join(x["t"] for x in inside))
                sm = difflib.SequenceMatcher(None, want, h, autojunk=False)
                if sum(b.size for b in sm.get_matching_blocks()) < 0.7 * len(want):
                    continue
                # it starts at the heard word where it matches best (the stretch of singing
                # can start with other words: "They don't make a sound... All the tiny...")
                at, best_r = u["start"], -1.0
                for k in range(len(inside)):
                    win = letters(" ".join(x["t"] for x in inside[k:k + n_sung + 1]))
                    r = difflib.SequenceMatcher(None, want, win, autojunk=False).ratio()
                    if r > best_r:
                        best_r, at = r, inside[k]["s"]
                if best_r < 0.6:
                    continue
                # where it goes: among the lines around that time
                line_at = []
                for p in range(len(seq)):
                    s = span(got, p, seq)
                    line_at.append(s[0] if s else None)
                p0 = sum(1 for t in line_at if t is not None and t < at)
                found_at[li] = max(0.0, at - 0.2)
                # the speech AI heard it here, so a so-so score is enough; try it just
                # before and after its neighbour too, and keep what fits the whole song best
                best = None
                for p in sorted({max(0, p0 - 1), p0, min(len(seq), p0 + 1)}):
                    cand = seq[:p] + [li] + seq[p:]
                    g = align(cand)
                    s = span(g, p, cand) if g else None
                    sc = [x for w in s[2] for x in w["score"]] if s else []
                    say(event="debug", text=f"put back {li} at {p}: span {s and s[:2]} score "
                        f"{sum(sc) / max(1, len(sc)):.2f} crammed {len(crammed(g, cand)) if g else -1}"
                        f" vs {len(crammed(got, seq))}")
                    if not (s and sc and sum(sc) / len(sc) >= 0.3
                            and (s[1] - s[0]) / weight(li, len(s[2])) >= 0.2) or \
                            len(crammed(g, cand)) > \
                            len(crammed(got, seq)):
                        continue
                    allsc = [x for w in g.values() for x in w["score"]]
                    fit = sum(allsc) / max(1, len(allsc))
                    if best is None or fit > best[0]:
                        best = (fit, cand, g)
                if best:
                    say(event="note", text=f"line {li + 1} put back at {round(at, 1)} s, "
                                           "where it's heard")
                    seq, got = best[1], best[2]
                    dropped.remove(li)
                    put_back.append(li)
                    break
                del found_at[li]
        # a short line ("I", "Hey!") gives the aligner too little to hold on to; when the
        # speech model heard just those words, alone, between its neighbours, it goes there
        for li in list(dropped):
            want = [letters(x) for w in range(starts[li], starts[li] + sizes[li])
                    for x in lyric_parts[w]]
            if not want or len(want) > 2 or len("".join(want)) >= 8:
                continue
            order = [clone_of.get(x, x) for x in seq]
            if any(x > y for x, y in zip(order, order[1:])):
                continue                         # a section is sung twice: which one? leave it
            below = [q for q in range(len(seq)) if order[q] < li]
            p0 = below[-1] + 1 if below else 0
            before = span(got, p0 - 1, seq) if p0 else None
            after = span(got, p0, seq) if p0 < len(seq) else None
            t0, t1 = (before[1] if before else 0.0), (after[0] if after else 1e9)
            free = [x for x in heard_words if t0 - 0.1 <= x["s"] and x["e"] <= t1 + 0.1]
            if [letters(x["t"]) for x in free] != want:
                continue
            found_at[li] = max(0.0, free[0]["s"] - 0.2)
            cand = seq[:p0] + [li] + seq[p0:]
            g = align(cand)
            if g and span(g, p0, cand) and len(crammed(g, cand)) <= len(crammed(got, seq)) + 1:
                say(event="note", text=f"line {li + 1} put back at {round(free[0]['s'], 1)} s, "
                                       "where it's heard")
                seq, got = cand, g
                dropped.remove(li)
                put_back.append(li)
            else:
                del found_at[li]

    # A lyric line that is heard again where it isn't written (the singer repeats a line, or a
    # few): it goes there too. Found from what the speech model heard in a stretch of singing
    # with no lyrics on it, and kept only when the lines explain the letters heard there.
    def lines_heard(words):
        """The lyric lines these heard words sound like, in order: [(line, seconds)]."""
        H = [(letters(w["t"]), w["s"]) for w in words]
        H = [h for h in H if h[0]]
        cands = {}
        for li in range(n_written):
            if sizes[li] and len("".join(parts_of(li))) >= 6:
                cands.setdefault(text_of[li], li)
        out, i = [], 0
        while i < len(H) and len(out) < 8:
            best = None
            for li in cands.values():
                ps = parts_of(li)
                L = "".join(ps)
                for m in range(max(1, len(ps) // 2), len(ps) + 3):
                    if i + m > len(H):
                        break
                    win = "".join(h for h, _ in H[i:i + m])
                    ratio = difflib.SequenceMatcher(None, L, win, autojunk=False).ratio()
                    if best is None or ratio > best[0]:
                        best = (ratio, li, m)
            if best and best[0] >= 0.6:
                # the window may start a word or two early ("...you please. It's lovely
                # weather"): the line starts at the word where it matches best
                L = "".join(parts_of(best[1]))
                j0, r0 = i, best[0]
                for j in range(i + 1, min(i + 4, i + best[2] - 1)):
                    r = difflib.SequenceMatcher(None, L, "".join(h for h, _ in H[j:i + best[2]]),
                                                autojunk=False).ratio()
                    if r > r0:
                        j0, r0 = j, r
                out.append((best[1], H[j0][1]))
                i += best[2]
            elif out:
                break
            else:
                i += 1
        return out

    def n_wrong(g, sq):
        return sum(1 for f in heard_vs_shown(g, sq) if f is False)

    tried = set()
    for _ in range(6 if heard_words else 0):
        placed = False
        # where to look: singing with no lyrics on it, and singing with the wrong lyrics on it
        # (a verse sung twice but written once: its neighbours get stretched over it)
        spots = [(u["start"], [x for x in heard_words
                               if u["start"] - 0.05 <= x["s"] <= u["end"] + 0.05], False)
                 for u in unsung(got)]
        spots += [(a, ws, True) for a, b, ws, r in wrong_runs(got, seq) if r >= 0.5]
        for at0, inside, covered_wrong in sorted(spots, key=lambda x: x[0]):
            if (round(at0, 1), covered_wrong) in tried:
                continue
            tried.add((round(at0, 1), covered_wrong))
            found = lines_heard(inside)
            if not found or (covered_wrong and len(found) < 2):
                continue
            new, pool, back = [], list(dropped), []
            for li, at in found:
                same = next((d for d in pool if text_of[d] == text_of[li] and d not in seq),
                            None)
                if same is not None:             # a line that was left out: this is its place
                    pool.remove(same)
                    back.append(same)
                    idx = same
                else:                            # sung again: a copy of the line
                    idx = copy_of(li)
                if not new:                      # only the first is held to where it was
                    found_at[idx] = max(0.0, at - 0.3)     # heard: word times are rough
                new.append(idx)
            first = found[0][1]
            p0 = 0
            for q in range(len(seq)):
                sp = span(got, q, seq)
                if sp and sp[0] < first:
                    p0 = q + 1
            align(seq)
            before, cram0, wrong0 = explained(), len(crammed(got, seq)), n_wrong(got, seq)
            best = None
            # lines stretched over this singing may belong before it or after it: try both
            tries = {max(0, p0 - 1), p0, min(len(seq), p0 + 1)} if covered_wrong else {p0}
            if not covered_wrong and p0 and inside:
                # the line showing just before it can be stretched right across this singing
                # (its first word came early, the rest late): then these lines go before it
                sp = span(got, p0 - 1, seq)
                # (not when she typed that line's time: the new lines' time would push it aside)
                if sp and sp[1] >= inside[-1]["e"] - 0.5 and hint_of(seq[p0 - 1]) is None:
                    tries.add(p0 - 1)
            for p in sorted(tries):
                use = list(new)
                if covered_wrong:
                    # the run of mismatched words often runs on into lines that are written
                    # there already: stop at the first found line that comes next anyway
                    nxt = {text_of[x] for x in seq[p:p + 3]}
                    for k, x in enumerate(use):
                        if k and text_of[x] in nxt:
                            use = use[:k]
                            break
                    if len(use) < 2:
                        continue
                cand = seq[:p] + use + seq[p:]
                g = align(cand)
                gain = explained() - before
                fits = bool(g) and len(crammed(g, cand)) <= cram0 and all(
                    p + k not in crammed(g, cand) for k in range(len(use)))
                less = wrong0 - n_wrong(g, cand) if g else -99
                say(event="debug", text=f"heard again at {round(at0, 1)}: lines "
                    f"{[clone_of.get(x, x) + 1 for x in use]} at {p}: explain {gain} letters, "
                    f"fits {fits}, {less} fewer mismatched words")
                # singing that already had (wrong) lyrics on it: only when clearly better
                if fits and gain >= 0 and (not covered_wrong or less >= 3) and \
                        (best is None or (less, gain) > best[0]):
                    best = ((less, gain), cand, g, use)
            if best:
                _, cand, g, use = best
                seq, got, placed = cand, g, True
                new = use
                for x in [b for b in back if b in use]:
                    dropped.remove(x)
                    put_back.append(x)
                copies = [x for x in new if x in clone_of]
                if copies:
                    again.append({"at": round(first, 2), "line": clone_of[copies[0]],
                                  "lines": len(copies)})
                say(event="note", text=f"lines {[clone_of.get(x, x) + 1 for x in new]} are "
                                       f"heard at {round(first, 1)} s; put there")
                break
            for x in new:
                found_at.pop(x, None)
        if not placed:
            break
    em = keep_em

    # Which of the lines sung are the "added" ones: the lyrics as written are matched to the
    # lines as sung, in order, and what's left over is the extra singing. So when a chorus is
    # sung as written and then a line or two of it once more, the lines at the end are marked
    # (for her to keep or take out), not the ones in the middle that happened to get the copy.
    line_id = [clone_of.get(li, li) for li in seq]
    is_copy = [li in clone_of for li in seq]
    if any(is_copy):
        in_seq = set(seq)
        written = [li for li in range(n_written) if li in in_seq]
        # the longest run of written lines found in order among the sung ones, each as early as
        # it can be: so the leftovers are the later singing, wherever in the song it comes
        wt, st_ = [text_of[li] for li in written], [text_of[li] for li in seq]
        nw, ns = len(wt), len(st_)
        best = [[0] * (ns + 1) for _ in range(nw + 1)]
        for i in range(nw - 1, -1, -1):
            for j in range(ns - 1, -1, -1):
                best[i][j] = best[i + 1][j + 1] + 1 if wt[i] == st_[j] else \
                    max(best[i + 1][j], best[i][j + 1])
        match, i, j = {}, 0, 0
        while i < nw and j < ns:
            if wt[i] == st_[j]:
                match[j] = written[i]
                i, j = i + 1, j + 1
            elif best[i + 1][j] >= best[i][j + 1]:
                i += 1
            else:
                j += 1
        for text in {text_of[li] for li in seq if li in clone_of}:
            pos = [q for q, li in enumerate(seq) if text_of[li] == text]
            n = sum(1 for q in pos if is_copy[q])
            left = [q for q in pos if q not in match]
            if len(left) >= n:
                for q in pos:
                    is_copy[q] = q in left[-n:]
                    if q in match:
                        line_id[q] = match[q]

    out_lines = []
    for p, li in enumerate(seq):
        ws = []
        for k in range(sizes[li]):
            w = got.get((p, k))
            if w is None:
                ws.append(None)
                continue
            a, b = w["start"] * frame_sec, w["end"] * frame_sec
            for u0, u1, _ in unknown:            # a word split around singing that isn't in the
                if a < u0 and b > u1:            # lyrics belongs after it, where it's sung
                    a = min(b - 0.12, u1 + 0.3)
            ws.append({"start": round(a, 3), "end": round(b, 3),
                       "score": round(sum(w["score"]) / len(w["score"]), 3)})
        out_lines.append({"line": line_id[p], "words": ws, "copy": is_copy[p]})
    Path(spec["out"]).write_text(json.dumps({
        "lines": out_lines, "dropped_lines": dropped, "unsung": unsung(got) if heard else [],
        "put_back": [clone_of.get(x, x) for x in put_back], "bad_hints": bad_hints + [
            li for li, h in enumerate(spec.get("hints") or [])
            if h is not None and li not in bad_hints and li not in dropped and
            li not in {seq[p] for p, _ in anchors(seq)}],
        "added": [{"lines": n} for _, n in added], "again": again,
        "heard_words": len(heard)}), encoding="utf8")
    say(event="done")


if __name__ == "__main__":
    try:
        main()
    except Exception as ex:
        say(event="fatal", text=f"{type(ex).__name__}: {ex}"[:500])
