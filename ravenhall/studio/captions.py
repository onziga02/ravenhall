"""On-screen text: word-by-word captions, the hook and the ad label, as an ASS subtitle file."""
import re

W, H = 1080, 1920
HEAD = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Words,Inter,78,&H00FFFFFF,&H00FFFFFF,&H00101010,&H00000000,1,0,0,0,100,100,0,0,1,6,0,8,110,150,1330,1
Style: Hook,Inter,64,&H00141414,&H00141414,&H00FFFFFF,&H00FFFFFF,1,0,0,0,100,100,0,0,3,18,0,8,110,110,330,1
Style: Ad,Inter,40,&H00FFFFFF,&H00FFFFFF,&H50101010,&H50101010,1,0,0,0,100,100,0,0,3,10,0,7,60,60,230,1

[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
"""
BRIGHT = r"{\c&H3CD7FF&}"  # warm yellow, written blue-green-red


def clock(s):
    cs = max(0, round(s * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


def safe(text):
    """Text that can't be mistaken for styling commands."""
    return re.sub(r"\s+", " ", text.replace("\\", "/").replace("{", "(").replace("}", ")")).strip()


def _plain(w):
    return re.sub(r"[^\w']+", "", w.lower())


def fix(words, fixes):
    """Corrects misheard words. Each line of `fixes` reads: heard = shown."""
    for line in fixes.splitlines():
        heard, _, shown = line.partition("=")
        want = [_plain(x) for x in heard.split() if _plain(x)]
        if not want or not shown.strip():
            continue
        out, i = [], 0
        while i < len(words):
            part = words[i:i + len(want)]
            if [_plain(w[0]) for w in part] == want:
                tail = re.search(r"[.,!?…]*$", part[-1][0])[0]
                out.append([shown.strip() + tail, part[0][1], part[-1][2]])
                i += len(want)
            else:
                out.append(words[i])
                i += 1
        words = out
    return words


def groups(words, most=18):
    """Short lines of up to four words that never run across a pause or the end of a sentence."""
    out, cur = [], []
    for w in words:
        if cur and (len(cur) == 4 or len(" ".join(x[0] for x in cur)) + len(w[0]) + 1 > most or w[1] - cur[-1][2] > 0.6 or re.search(r"[.!?…]$", cur[-1][0])):
            out.append(cur)
            cur = []
        cur.append(w)
    return out + [cur] if cur else out


def build(words, seconds, hook="", ad=True, show_words=True):
    """`words` are [[text, start, end], …] with times counted from the start of the clip."""
    ev = []

    def line(layer, a, b, style, text):
        if b - a > 0.01:
            ev.append(f"Dialogue: {layer},{clock(a)},{clock(b)},{style},,0,0,0,,{text}")

    if ad:
        line(2, 0, seconds, "Ad", "Ad")
    if hook.strip():
        line(1, 0, min(3.5, seconds), "Hook", safe(hook))
    if show_words:
        gs = groups(words)
        for n, g in enumerate(gs):
            after = gs[n + 1][0][1] if n + 1 < len(gs) else seconds
            for i, w in enumerate(g):
                start = max(0, g[0][1] if i == 0 else w[1])
                end = g[i + 1][1] if i + 1 < len(g) else min(w[2] + 0.35, after, seconds)
                line(0, start, end, "Words", " ".join(BRIGHT + safe(x[0]) + r"{\r}" if k == i else safe(x[0]) for k, x in enumerate(g)))
    return HEAD + "\n".join(ev) + "\n"
