#!/usr/bin/env python3
"""Rebuild with python render_explainer.py [--previews-only].

Needs Python with numpy and pycairo, ffmpeg/ffprobe, uvx, and the families
Liberation Serif, Noto Sans and JetBrainsMono Nerd Font. The human-edited
EcoHuman pass is frozen in narration_script.json. Cached Edge speech allows
exact offline re-renders. Remove the corresponding voice MP3 to resynthesize.
"""

import argparse
import json
import math
import os
import re
import subprocess as sp
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from hashlib import sha256
from math import cos, pi, sin, tau
from pathlib import Path

import cairo as cr
import numpy as np

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
WORK = ROOT / ".work"
for folder in [WORK / "tmp", ROOT / "voice", ROOT / "previews"]:
    folder.mkdir(parents=True, exist_ok=True)
os.environ.update(
    TMPDIR=str(WORK / "tmp"),
    UV_CACHE_DIR=str(WORK / "uv"),
    XDG_CACHE_HOME=str(WORK / "cache"),
    PYTHONDONTWRITEBYTECODE="1",
)
SCRIPT = json.loads(Path("narration_script.json").read_text())
W, H, FPS, SR = 1920, 1080, 30, 48000
SPF = SR // FPS
PAUSE = 0.46


def duration(path):
    return float(
        sp.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path]
        )
    )


def speak(i):
    text = SCRIPT["scenes"][i]
    for original, spoken in SCRIPT["pronunciation"].items():
        text = text.replace(original, spoken)
    args = ["-v", SCRIPT["voice"], "--rate=" + SCRIPT["rate"], "-t", text]
    key = sha256(repr(args).encode()).hexdigest()[:10]
    mp3 = Path(f"voice/scene_{i + 1}_{key}.mp3")
    sub = mp3.with_suffix(".srt")
    for attempt in range(6):
        if mp3.exists() and mp3.stat().st_size > 5000 and sub.exists() and sub.stat().st_size:
            break
        result = sp.run(
            ["uvx", "edge-tts@7.4.3", *args, "--write-media", mp3, "--write-subtitles", sub],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            break
        mp3.unlink(missing_ok=True)
        if attempt == 5:
            raise RuntimeError(result.stderr)
        time.sleep(2 + attempt)
    raw_duration = duration(mp3)
    data = sp.check_output(
        ["ffmpeg", "-loglevel", "error", "-i", mp3, "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"]
    )
    pcm = np.frombuffer(data, dtype="<i2")
    # Reject an interrupted stream, even if the client wrote an MP3.
    stamps = re.findall(r"--> (\d+):(\d+):(\d+),(\d+)", sub.read_text())
    if not stamps:
        raise ValueError(f"No sentence markers for {mp3}")
    hh, mm, ss, ms = map(int, stamps[-1])
    if abs(hh * 3600 + mm * 60 + ss + ms / 1000 - raw_duration) > 0.35:
        raise ValueError(f"Check incomplete audio for {mp3}")
    # Preserve soft consonants while removing the variable Edge leader/tail.
    active = np.flatnonzero(np.abs(pcm.astype(float)) > 65)
    a, b = max(0, active[0] - 1920), active[-1] + 1920
    wav = WORK / f"voice_{i + 1}.wav"
    with wave.open(str(wav), "wb") as out:
        out.setparams((1, 2, SR, 0, "NONE", "NONE"))
        out.writeframes(pcm[a:b].tobytes())
    length = duration(wav)
    print(f"{mp3}: raw {raw_duration:.3f}s, trimmed {length:.6f}s", flush=True)
    return {"source": str(mp3), "raw": raw_duration, "trim": a / SR, "seconds": length}


def voices():
    with ThreadPoolExecutor(2) as pool:
        shots = list(pool.map(speak, range(6)))
    t = 0.36
    for shot in shots:
        shot["start"] = t
        t += shot["seconds"] + PAUSE
    frames = math.ceil((t + 0.85) * FPS)
    print("Total", frames / FPS, flush=True)
    (WORK / "timing.json").write_text(json.dumps(shots, indent=2))
    return shots, frames


def rms(x):
    return float(np.sqrt(np.mean(x * x)))


def score(n):
    """Original 6/8 miniature. Crossfading voicings, damped wooden mallets."""
    rng = np.random.default_rng(435)
    pad = np.zeros((n, 2), dtype=np.float32)
    mallet = np.zeros_like(pad)
    chords = [
        (38, 50, 57, 61, 64, 66),
        (35, 50, 57, 59, 62, 66),
        (43, 50, 54, 59, 62, 69),
        (40, 52, 55, 59, 62, 66),
        (45, 52, 55, 59, 62, 64),
        (42, 49, 57, 61, 64, 69),
        (43, 50, 54, 57, 59, 62),
        (38, 50, 57, 61, 64, 66),
    ]
    sequence = [0, 1, 2, 3, 4, 5, 2, 0, 1, 5, 2, 3, 4, 2, 7]
    bar = n / SR / len(sequence)
    for j, c in enumerate(sequence):
        chord = chords[c]
        for k, note in enumerate(chord):
            start = int(SR * (bar * j + rng.uniform(0, 0.19)))
            t = np.arange(min(n - start, int((bar + 1.8) * SR))) / SR
            x = 440 * tau * 2 ** ((note - 69) / 12) * t
            env = (
                np.sin(np.minimum(1, t / 1.35) * pi / 2) ** 2
                * np.cos(np.clip((t - bar + 0.28) / 2, 0, 1) * pi / 2) ** 2
            )
            for side in range(2):
                phase = x * (1 + (0.00085 if side else -0.00085)) + rng.uniform(-0.4, 0.4)
                note_wave = np.sin(phase) + 0.18 * np.sin(phase * 2) + 0.055 * np.sin(phase * 3)
                pad[start : start + len(t), side] += env * note_wave * (0.9 if k < 3 else 0.54)
        pattern = [(0, 3), (2, 5), (4.5, 4)] if j % 2 == 0 else [(1, 4), (3, 2)]
        if j % 4 == 3:
            pattern = [(0, 5), (3.5, 3)]
        if j == len(sequence) - 1:
            pattern = [(0, 4), (1, 5), (2, 1)]
        for beat, idx in pattern:
            start = int((bar * (j + beat / 6) + 0.3 + rng.uniform(-0.024, 0.024)) * SR)
            t = np.arange(min(n - start, int(3.6 * SR))) / SR
            f = 440 * 2 ** ((chord[idx] - 69) / 12)
            x = tau * f * t
            y = (1 - np.exp(-t * 110)) * (
                np.sin(x) * np.exp(-3.2 * t)
                + 0.18 * np.sin(2.01 * x) * np.exp(-6 * t)
                + 0.095 * np.sin(4.02 * x) * np.exp(-12 * t)
            )
            pan = rng.uniform(0.27, 0.73)
            mallet[start : start + len(t)] += y[:, None] * np.sqrt([pan, 1 - pan])
    # Diffuse low-level early reflections, alternating sides.
    for delay, gain in [(0.049, 0.22), (0.083, 0.18), (0.152, 0.21), (0.262, 0.14), (0.437, 0.09)]:
        d = round(delay * SR)
        mallet[d:] += gain * mallet[:-d, ::-1]
    return pad / rms(pad) + 0.52 * mallet / rms(mallet)


def audio(shots, frames):
    n = frames * SPF
    vo = np.zeros(n, dtype=np.float32)
    for i, shot in enumerate(shots):
        buf = sp.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                WORK / f"voice_{i + 1}.wav",
                "-af",
                "highpass=f=76,acompressor=threshold=0.065:ratio=2.6:attack=6:release=115",
                "-f",
                "f32le",
                "-",
            ]
        )
        s = np.frombuffer(buf, np.float32)
        start = round(shot["start"] * SR)
        vo[start : start + len(s)] = s / rms(s)
    music = score(n)
    # Look ahead 125 ms. Long release avoids pumping between syllables.
    levels = np.sqrt(np.mean(vo.reshape(frames, SPF) ** 2, axis=1))
    env = np.minimum(levels * 7, 1)
    for i in range(frames - 2, -1, -1):
        env[i] = max(env[i], env[i + 1] - 0.155)
    for i in range(1, frames):
        env[i] = max(env[i], env[i - 1] - 0.045)
    t = np.arange(n) / SR
    duck = np.interp(t, np.arange(frames) / FPS, env)
    fade = (
        np.sin(np.clip(t / 1.65, 0, 1) * pi / 2) ** 2
        * np.sin(np.clip((n / SR - t) / 2.2, 0, 1) * pi / 2) ** 2
    )
    music *= (fade * 10 ** ((-15.5 - duck * 4.2) / 20))[:, None] * (rms(vo) / rms(music))
    print("Music dB relative to speech", round(20 * math.log10(rms(music) / rms(vo)), 2))
    mix = (vo[:, None] + music) * 0.155
    inp = ["ffmpeg", "-hide_banner", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-"]
    filt = "alimiter=limit=0.79:attack=5:release=85:level=false:latency=true"
    # Measure the actual gated stereo result before the final gain stage.
    report = sp.run(
        inp + ["-af", filt + ",ebur128", "-f", "null", "-"],
        input=mix.tobytes(),
        stderr=sp.PIPE,
        check=True,
    ).stderr.decode()
    gain = -14.25 - float(re.findall(r"I:\s+(-?[\d.]+) LUFS", report)[-1])
    sp.run(
        inp
        + [
            "-loglevel",
            "error",
            "-af",
            f"volume={gain}dB," + filt,
            "-c:a",
            "pcm_s24le",
            WORK / "mix.wav",
        ],
        input=mix.tobytes(),
        check=True,
    )


# Vector ink and paper. All positions are in full HD pixels.
PAPER, INK, GREEN, GOLD, RED, VIOLET = ("fff8f2", "1f2421", "1f6f5c", "c97a1b", "b83b3b", "6b4c8a")
SAGE, SAND, LILAC, BLUSH = "b9d9c7", "f6d298", "d8c8e5", "f5c9b9"
GREY, HAIR, WHITE, DARK = "635c52", "bbab95", "fffdf6", "124336"
SERIF, SANS, MONO = "Liberation Serif", "Noto Sans", "JetBrainsMono Nerd Font"
ITAL, BOLD = cr.FONT_SLANT_ITALIC, cr.FONT_WEIGHT_BOLD
C = None


def clamp(x):
    return min(1.0, max(0.0, x))


def ease(t, start=0, span=1):
    u = clamp((t - start) / span)
    return u * u * (3 - 2 * u)


def mix(a, b, u):
    return a + (b - a) * u


@lru_cache(None)
def rgb(color):
    return tuple(x / 255 for x in bytes.fromhex(color))


def ink(color, alpha=1):
    if isinstance(color, str):
        C.set_source_rgba(*rgb(color), alpha)
    else:
        C.set_source(color)


def gradient(x, y, u, v, *colors):
    g = cr.LinearGradient(x, y, u, v)
    for i, c in enumerate(colors):
        g.add_color_stop_rgb(i / (len(colors) - 1), *rgb(c))
    return g


def paint(fill, stroke, width):
    if fill:
        ink(fill)
        C.fill_preserve()
    if stroke:
        ink(stroke)
        C.set_line_width(width)
        C.stroke()
    C.new_path()


def box(x, y, w, h, fill=None, stroke=INK, lw=3, r=0):
    if r:
        for i, (a, b) in enumerate(
            [(x + w - r, y + r), (x + w - r, y + h - r), (x + r, y + h - r), (x + r, y + r)]
        ):
            C.arc(a, b, r, (i - 1) * pi / 2, i * pi / 2)
        C.close_path()
    else:
        C.rectangle(x, y, w, h)
    paint(fill, stroke, lw)


def oval(x, y, rx, ry, fill=None, stroke=INK, lw=3):
    C.save()
    C.translate(x, y)
    C.scale(rx, ry)
    C.arc(0, 0, 1, 0, tau)
    C.restore()
    paint(fill, stroke, lw)


def dot(x, y, r, fill, stroke=INK, lw=3):
    oval(x, y, r, r, fill, stroke, lw)


def path(pts, fill=None, stroke=INK, lw=3, closed=False):
    C.move_to(*pts[0])
    for pt in pts[1:]:
        (C.line_to if len(pt) == 2 else C.curve_to)(*pt)
    if closed:
        C.close_path()
    paint(fill, stroke, lw)


def line(pts, color=INK, lw=3, dash=()):
    C.set_dash(dash)
    path(pts, None, color, lw)
    C.set_dash([])


def poly(pts, fill, stroke=INK, lw=3):
    path(pts, fill, stroke, lw, True)


def arrow(pts, color=INK, lw=3):
    line(pts, color, lw)
    x, y = pts[-1][-2:]
    a, b = pts[-1][-4:-2] if len(pts[-1]) == 6 else pts[-2][-2:]
    d = math.atan2(y - b, x - a)
    poly(
        [(x + 3 * cos(d), y + 3 * sin(d))]
        + [(x - 19 * cos(d + i), y - 19 * sin(d + i)) for i in [-0.39, 0.39]],
        color,
        None,
    )


def text(x, y, s, size=36, color=INK, font=SANS, align="c", bold=False, italic=False, tracking=0):
    C.select_font_face(font, ITAL if italic else 0, BOLD if bold else 0)
    C.set_font_size(size)
    length = C.text_extents(s).x_advance + tracking * (len(s) - 1)
    left = x - {"c": 0.5, "r": 1, "l": 0}[align] * length
    C.new_path()
    C.move_to(left, y)
    ink(color)
    if tracking:
        for glyph in s:
            C.show_text(glyph)
            C.rel_move_to(tracking, 0)
    else:
        C.show_text(s)
    C.new_path()


def label(x, y, s, color=GREY, align="c", size=23):
    text(x, y, s, size, color, SANS, align, True, tracking=3)


def local(x, y, angle=0, scale=1):
    C.save()
    C.translate(x, y)
    C.rotate(angle)
    C.scale(scale, scale)


def hatch(x, y, w, h, color, spacing=10, alpha=0.27):
    C.save()
    C.rectangle(x, y, w, h)
    C.clip()
    ink(color, alpha)
    C.set_line_width(1.6)
    for i in range(0, int(w + h), spacing):
        C.move_to(x + i, y)
        C.line_to(x + i - h, y + h)
    C.stroke()
    C.restore()


def shadow(x, y, rx, ry):
    local(x, y)
    C.scale(rx, ry)
    g = cr.RadialGradient(0, 0, 0, 0, 0, 1)
    for p, a in [(0, 0.21), (0.7, 0.075), (1, 0)]:
        g.add_color_stop_rgba(p, 0.35, 0.22, 0.1, a)
    dot(0, 0, 1, g, None)
    C.restore()


def leader(x, y, dx, dy, s, col=INK, align="l"):
    end = x + dx
    direction = 1 if align == "l" else -1
    line([(x, y), (end - 32 * direction, y + dy), (end, y + dy)], GREY, 2)
    dot(x, y, 5, col, None)
    text(end + 12 * direction, y + dy + 10, s, 31, col, SANS, align)


def rosette(x, y, t, r=25):
    local(x, y, t * 0.075, r / 25)
    for i in range(9):
        C.rotate(tau / 9)
        oval(0, -12, 6.5, 13, None, GREEN, 2.8)
    dot(0, 0, 5, GOLD, None)
    C.restore()


def masthead(t):
    rosette(116, 85, t)
    label(160, 94, "ORIGIN TECHNOLOGY", GREEN, "l", 23)
    line([(510, 85), (1595, 85)], HAIR, 1.6)
    text(1820, 96, "David Kaplan", 34, INK, SERIF, "r", italic=True)


def title(s, t):
    text(960, 220 + 13 * (1 - ease(t, -0.1, 0.75)), s, 83, INK, SERIF)


def check(x, y, r, ok=True):
    col = GREEN if ok else RED
    dot(x, y, r, col, INK, 3)
    dot(x, y, r * 0.83, None, SAGE if ok else BLUSH, 1.8)
    if ok:
        line(
            [(x - 0.45 * r, y), (x - 0.12 * r, y + 0.32 * r), (x + 0.46 * r, y - 0.36 * r)],
            WHITE,
            r * 0.14,
        )
    else:
        for d in [1, -1]:
            line([(x - 0.32 * r, y - 0.32 * r * d), (x + 0.32 * r, y + 0.32 * r * d)], WHITE, r * 0.14)


@lru_cache(1)
def paper():
    rng = np.random.default_rng(292)
    grain = rng.normal(-0.3, 1.75, (H, W, 1)).astype(np.int16)
    pixels = np.empty((H, W, 4), np.uint8)
    pixels[:, :, :3] = np.clip(grain + np.array([242, 248, 255]), 0, 255)
    pixels[:, :, 3] = 255
    return cr.ImageSurface.create_for_data(pixels, cr.FORMAT_RGB24, W, H)


def grid(x, y, w, h):
    for i in range(x, x + w, 22):
        for j in range(y, y + h, 22):
            C.rectangle(i, j, 1.8, 1.8)
    ink("ae916e", 0.32)
    C.fill()


def enter(progress, rise=18):
    """Reveal a piece of a diagram as the speaker introduces it."""
    C.save()
    C.push_group()
    C.translate(0, rise * (1 - progress))


def finish(progress):
    C.pop_group_to_source()
    C.paint_with_alpha(progress)
    C.restore()


def intro(t):
    text(115, 305, "Can an AI read", 108, INK, SERIF, "l")
    text(115, 420, "machine code?", 119, GREEN, SERIF, "l", italic=True)
    label(120, 530, "240 × 240   MATRIX MULTIPLY", GREY, "l")
    line([(120, 570), (830, 570)], HAIR, 2)
    # A fan of assembly listings expands from a single matrix.
    grid(975, 200, 845, 726)
    opened = ease(t, 1.35, 3.8) * (1 - ease(t, 8.65, 1.75))
    shadow(1400, 866, 390, 63)
    for i in range(9):
        u = i / 8
        f = ease(t, 1.6 + 0.19 * i, 1.9) * (1 - ease(t, 8.65, 1.65))
        local(
            1385 + (u - 0.5) * 365 * f,
            525 + 75 * f * (u - 0.5) ** 2 + 6 * sin(t + i * 0.07),
            (0.57 * u - 0.285) * f,
        )
        box(-192, -265, 384, 530, ("e4cba8", SAND, WHITE)[i % 3], INK, 3, 13)
        if i == 8:
            line([(-160, -208), (160, -208)], GREY, 2)
            text(-155, -224, "x86_64", 22, INK, MONO, "l", True)
            for j in range(22):
                x = -153 + 16 * (j % 3)
                for k in range(4):
                    size = 25 + (j * 17 + k * 23) % 51
                    if x + size > 166:
                        break
                    y = -182 + j * 19
                    line([(x, y), (x + size, y)], [GREEN, INK, GOLD, GREY][(k + j // 3) % 4], 7)
                    x += size + 14
        C.restore()
    local(1385 - 260 * opened, 522 + 125 * opened + 6 * sin(t), -0.18 * opened, 1.17 - 0.19 * opened)
    box(-145, -145, 300, 300, "dac29e", INK, 3, 16)
    box(-151, -151, 300, 300, WHITE, INK, 3, 16)
    for i in range(9):
        for j in range(9):
            col = [SAGE, "75a895", GREEN, SAND, GOLD, DARK][(i * j + 2 * i + 3 * j + i * i) % 6]
            if abs(i + j - 18 * ((t * 0.37) % 1)) < 0.75:
                col = "f7b34b"
            box(i * 29 - 130, j * 29 - 130, 25, 25, col, None, r=4)
    C.restore()
    # Reveal only the measured counts, never invented intermediate values.
    for x, number, s, col, at in [
        (116, "14,306", "Disassembly", RED, 2.25),
        (559, "202", "Folded index", GREEN, 4.25),
    ]:
        u = ease(t, at, 0.78)
        if u:
            C.push_group()
            text(x, 710 + 32 * (1 - u), number, 121, col, SERIF, "l", True)
            text(x + 5, 774, s, 34, INK, SANS, "l")
            C.pop_group_to_source()
            C.paint_with_alpha(u)
    if t > 2.25:
        label(121, 846, "BPE TOKENS", GREY, "l")
    if t > 5.8:
        for i, s in enumerate(["Types", "Effects", "Contracts"]):
            x = 1105 + 265 * i
            u = ease(t, 5.8 + 0.48 * i, 0.55)
            if u:
                text(x, 977, s, 37, GREY, SERIF, italic=True)
                extent = [58, 70, 95][i]
                line([(x - extent, 972), (x - extent + 2 * extent * u, 972 - 17 * u)], RED, 4)


def strand(points, color, width=14):
    line(points, INK, width + 5)
    line(points, color, width)
    line([(x, y - width * 0.22) for x, y in points], WHITE, 1.45)


def cell(t):
    title("How a cell reads a gene", t)
    # Double membrane and the chromatin spools in the nucleus.
    y = 620
    for radius, fill in [
        (340, "f8e4c9"),
        (330, gradient(146, 350, 762, 925, WHITE, "f8e3c3")),
        (255, "d3b794"),
        (244, "fff7e7"),
    ]:
        dot(486, y, radius, fill, INK, 2.6)
    for i in range(72):
        a = i * tau / 72
        line(
            [
                (486 + 331 * cos(a), y + 331 * sin(a)),
                (486 + 339 * cos(a + 0.012), y + 339 * sin(a + 0.012)),
            ],
            GREY,
            1.1,
        )
    for i, (x0, y0, angle) in enumerate(
        [
            (410, 486, -0.6),
            (550, 465, 0.32),
            (345, 627, 1.16),
            (461, 605, -1.12),
            (424, 770, 0.68),
            (589, 765, -0.63),
        ]
    ):
        local(x0, y0, angle + 0.06 * sin(1.6 * t + i))
        for j in range(8):
            x = (j - 3.5) * (8 + 1.7 * cos(t + i))
            oval(
                x, 0, 32, 46, gradient(x - 40, -36, x + 24, 34, "ede3d0", "c4a887", "997e67"), INK, 2.4
            )
            oval(x, 0, 25, 39, None, WHITE, 1.3)
        oval(x, 0, 20, 30, None, GREY, 2)
        C.restore()
    leader(300, 455, -78, -114, "Nucleus", INK, "r")
    leader(555, 435, 160, -120, "Chromatin")
    # Local unwinding, followed by an RNA strand leaving the nuclear pore.
    u = ease(t, 4.75, 2.35)
    local(615, 600)
    for j in range(5):
        oval(j * 6 - 14, 0, 43, 57, SAND, GOLD, 4)
    unfolding = ease(t, 4.9, 1.5)
    C.scale(0.6 + 0.4 * unfolding, 0.74 + 0.26 * unfolding)
    for x in range(0, 114, 9):
        a = 0.084 * x + t * 1.65
        line([(x, 34 * sin(a)), (x, -34 * sin(a))], GOLD, 4)
    for q in [-1, 1]:
        strand([(x, 34 * q * sin(0.084 * x + t * 1.65)) for x in range(114)], "e9a037", 8)
    C.restore()
    show = 0.83 + 0.17 * ease(t, 4.65, 1.1)
    enter(show, 0)
    leader(653, 552, 213, -114, "Open gene", "a25c0e")
    finish(show)
    rib = 1310

    def ry(x):
        return 626 + 35 * sin((x - 770) * 0.015 - 0.86 * t)

    pts = [(x, ry(x)) for x in range(730, 1515, 2)]
    show = 0.82 + 0.18 * ease(t, 5.5, 1.2)
    enter(show, 0)
    for j in range(26):
        x = 761 + int((j * 28 + t * 59) % 728)
        line([(x, ry(x)), (x + 6, ry(x) + 21)], [GREEN, GOLD, VIOLET][j % 3], 5)
    strand(pts, GREEN)
    end = 3 + int((len(pts) - 4) * u)
    if u > 0:
        strand(pts[:end], "50a082", 12)
        dot(*pts[end - 1], 10, SAND, INK, 2)
    leader(991, ry(991), 76, 188, "mRNA", GREEN)
    finish(show)
    local(rib, ry(rib))
    for dy, sy in [(25, 1), (-23, -1)]:
        local(0, dy)
        C.scale(1, sy)
        poly(
            [
                (-110, 3),
                (-137, 46, -112, 87, -51, 88),
                (20, 90, 94, 115, 113, 57),
                (125, 16, 100, -7, 69, -4),
                (3, -2, -91, -30, -110, 3),
            ],
            gradient(-90, 0, 80, 95, "ffd999", "df8f34", "b85e1b"),
            INK,
            3.5,
        )
        line([(-102, 26), (-113, 78, -47, 76, -6, 76)], SAND, 4)
        C.restore()
    C.restore()
    leader(1303, ry(1303) - 78, 65, -159, "Ribosome")
    # Folded peptide ribbon, drawn in crossing segments.
    coil = [(1410, ry(rib) - 47), (1483, 462, 1536, 554, 1565, 604)]
    line(coil, INK, 19)
    line(coil, VIOLET, 13)
    local(1650, 605, 0.07 * sin(t))
    # Continuous trefoil projection, with an alternating over-under weave.
    peptide = []
    for a in range(361):
        v = tau * a / 360 + 0.17
        r = 45 * (2 + 0.86 * cos(3 * v))
        peptide.append((r * cos(2 * v), r * sin(2 * v)))
    for k in range(0, 360, 60):
        strand(peptide[k : k + 61], ["9677b0", "ad93c7", "795699"][k // 60 % 3], 25)
    for j in (30, 150, 270):
        strand(peptide[j - 18 : j + 19], "9677b0", 25)
    C.restore()
    leader(1638, 739, -32, 135, "Protein", VIOLET, "r")


def chemistry(t):
    title("What changed, and what stayed the same?", t)
    line([(955, 303), (955, 965)], HAIR, 1.8)
    label(505, 343, "CANONICAL GRAPH HASH", GREEN)
    label(1430, 343, "STATIC CHECKS", RED)
    for i, x in enumerate([309, 714]):
        local(x, 523)
        angle = pi / 6 * i * (1 - ease(t, 3, 2.7))
        rings = [(103 * cos(tau * k / 6 + angle), 103 * sin(tau * k / 6 + angle)) for k in range(6)]
        poly(rings, None, INK, 5)
        for k, (a, b) in enumerate(rings):
            col = [GREEN, GOLD, VIOLET, INK, SAGE, GOLD][k]
            dot(a, b, 20, col, INK, 3)
            dot(a - 5, b - 6, 4, WHITE, None)
        C.restore()
        s = "x" if i == 0 or t < 4.85 else "value"
        text(x, 537, s, 39, GREEN, MONO, bold=True)
        d = 1 if i == 0 else -1
        arrow([(x, 668), (x, 723, x + 46 * d, 750, x + 78 * d, 765)], GREY)
    # A fingerprint seal shared by both graphs.
    local(510, 829, 0, 0.78 + 0.22 * ease(t, 2.1, 1.5))
    shadow(4, 95, 162, 52)
    dot(0, 0, 132, DARK)
    dot(0, 0, 123, GREEN, SAGE, 2)
    for j in range(10):
        a = -0.85 + j * 0.52 + 0.22 * sin(t)
        C.arc(0, 0, 12 + j * 10.9, a, a + 5.6)
        paint(None, SAGE, 3.1)
    box(-129, -31, 258, 62, DARK, INK, 2, 9)
    text(0, 12, "#360017ce", 36, WHITE, MONO)
    C.restore()
    # The hatched area is the rejection region. An invalid literal stops here.
    show = 0.78 + 0.22 * ease(t, 6.9, 0.9)
    enter(show, 0)
    box(1067, 416, 710, 324, "fbecdf", None, r=18)
    hatch(1075, 424, 694, 308, RED, 13, 0.23)
    box(1067, 416, 710, 324, None, "ce9b81", 2, 18)
    for x, y in [(1155, 510), (1165, 646), (1677, 506), (1660, 650)]:
        dot(x, y, 43, SAGE, GREEN, 3)
        line([(x - 15, y), (x - 4, y + 10), (x + 15, y - 12)], GREEN, 4)
    u = ease(t, 7.5, 1.15)
    xx = 1320 + 113 * u
    line([(1320, 592), (1362, 514, 1406, 514, 1452, 576)], GOLD, 5, (4, 11))
    dot(xx, 592 - sin(u * pi) * 57, 64, WHITE, RED if u > 0.3 else GREEN, 4)
    text(
        xx,
        606 - sin(u * pi) * 57,
        "1.0" if u > 0.3 else "1",
        43,
        RED if u > 0.3 else GREEN,
        MONO,
        bold=True,
    )
    text(1425, 690, "expected i64", 27, INK, MONO)
    if t > 8:
        local(1495, 513, 0, 0.01 + 0.99 * ease(t, 8, 0.6))
        check(0, 0, 36, False)
        C.restore()
    finish(show)
    show = ease(t, 4.95, 0.73)
    enter(show)
    text(1430, 835, "77 of 132", 85, RED, SERIF, bold=True)
    text(1430, 899, "test mutations rejected", 35)
    finish(show)


def slab(x, y, w, d, h, top, left, right):
    """Diamond plate with two visible edges and engraved hatching."""
    poly([(x - w, y), (x, y + d), (x, y + d + h), (x - w, y + h)], left)
    poly([(x, y + d), (x + w, y), (x + w, y + h), (x, y + d + h)], right)
    for i in range(1, int(w / 12)):
        a = 12 * i
        b = d * (1 - a / w)
        line([(x + a, y + b + 4), (x + a - 4, y + b + h - 3)], INK, 1)
    poly([(x - w, y), (x, y - d), (x + w, y), (x, y + d)], top)
    line([(x - w + 13, y), (x, y + d - 6), (x + w - 13, y)], WHITE, 1.6)


def chip(x, y):
    local(x, y)
    slab(0, 0, 274, 108, 37, "398879", GREEN, DARK)
    for side in [-1, 1]:
        for j in range(11):
            a = side * (28 + j * 21)
            b = 108 - abs(a) * 108 / 274 + 18
            coords = [(a, b), (a + side * 22, b + 9), (a + side * 22, b + 28), (a + side * 39, b + 35)]
            line(coords, INK, 10)
            line(coords, SAND, 5)
    slab(0, -16, 185, 73, 13, "fce6c5", SAND, GOLD)
    text(0, -4, ".text", 40, DARK, MONO, bold=True)
    C.restore()


def container(t):
    title("Self-Carrying Chromatin Containers", t)
    grid(112, 312, 913, 630)
    x = 715
    shadow(x, 923, 318, 65)
    spread = ease(t, 0.35, 2.35)
    focus = ease(t, 10.3, 1.4)
    # The proof layer belongs only to the Rattle experiment.
    for i, (s, c, l, r) in enumerate(
        [
            ("prov", "e2d3bf", "c5a688", "a98e71"),
            ("proof", LILAC, "aa87c4", VIOLET),
            ("ast", SAND, "e8aa57", GOLD),
            ("idx", SAGE, "72a994", GREEN),
        ]
    ):
        y = 815 - i * (34 + 46 * spread) + focus * 10
        slab(x, y, 260, 93, 29, c, l, r)
        if s == "ast":
            for j in range(1, 6):
                v = j / 6
                line([(x - 260 + 260 * v, y + 93 * v), (x + 260 * v, y - 93 + 93 * v)], INK, 2.4)
        if spread > 0.84:
            line([(395, y + 15), (x - 261, y + 15)], GREY, 2)
            dot(395, y + 15, 5, INK, None)
            text(370, y + 26, ".karyon." + s, 33, VIOLET if i == 1 else INK, MONO, "r")
    cy = 658 - 253 * spread - 22 * focus + 4 * sin(t * 1.8)
    chip(x, cy)
    if spread > 0.84:
        text(375, cy + 13, "Loadable code", 32, GREEN, SANS, "r", True)
        line([(396, cy), (436, cy)], GREEN, 2)
        label(123, 535, "DISK ONLY", GREY, "l")
        text(120, 961, "Optional proof module", 28, VIOLET, SERIF, "l", italic=True)
    line([(1055, 307), (1055, 951)], HAIR, 2)
    show = ease(t, 2, 1.1)
    enter(show)
    label(1150, 340, "EXECUTABLE FORMATS", GREEN, "l")
    for i, (s, osname, start) in enumerate(
        [
            ("ELF", "Linux", 4.5),
            ("PE/COFF", "Windows", 6.8),
            ("Mach-O", "macOS", 7.8),
            ("WebAssembly", "Browsers", 8.8),
        ]
    ):
        y = 425 + i * 82
        pick = ease(t, start, 0.5)
        dot(1160, y - 12, 8 + 4 * pick, GREEN if i == 0 else SAND if pick else PAPER, INK, 2)
        text(1196, y, s, 39, GREEN if i == 0 else INK, SANS, "l", i == 0)
        text(1803, y, osname, 35, GREY, SERIF, "r", italic=True)
        line([(1149, y + 27), (1805, y + 27)], HAIR, 1.6)
        if pick and i:
            line([(1149, y + 27), (1149 + 656 * pick, y + 27)], GOLD, 2.5)
    text(1150, 746, "Linux ELF is the reference build.", 30, GREY, SERIF, "l", italic=True)
    finish(show)
    u = ease(t, 12.2, 1.6)
    show = ease(t, 5.9, 1.25)
    enter(show)
    text(1140, 910, "0 B", 118 + 26 * u, GREEN, SERIF, "l", True)
    text(1430, 900, "extra runtime RAM", 35, INK, SANS, "l")
    finish(show)
    if u:
        line([(1148, 945), (1148 + 650 * u, 945 - 6 * u)], GREEN, 4)


def patch(t):
    title("One edit, no source checkout", t)
    label(396, 358, "FUNCTION INDEX", GREEN)
    label(978, 358, "KARYON SOURCE", GREEN)
    label(1547, 358, "REBUILT BINARY", GREEN)
    # Index cards slide out of an expanding file. Only one is selected.
    grid(110, 408, 1660, 398)
    shadow(375, 808, 310, 43)
    poly(
        [
            (159, 761),
            (159, 453),
            (159, 430, 165, 419, 185, 419),
            (294, 419),
            (329, 451),
            (569, 451),
            (591, 451, 598, 463, 598, 483),
            (598, 761),
        ],
        SAND,
    )
    hatch(173, 470, 405, 255, GOLD)
    opened = ease(t, 1, 1.7)
    chosen = ease(t, 2.55, 1.25)
    for i, s in enumerate(["clamp", "score_item", "sum_window", "main"]):
        y = 643 + (i - 3) * (58 + 5 * opened)
        x = 204 + (25 if i % 2 else 0) + 25 * (opened - 1) + (58 * chosen if i == 1 else 0)
        selected = i == 1 and t > 2.5
        box(x, y, 351, 77, GREEN if selected else WHITE, INK, 3, 8)
        dot(x + 28, y + 30, 7, SAND if selected else HAIR, INK, 2)
        text(x + 55, y + 40, s, 30, WHITE if selected else INK, MONO, "l")
    poly(
        [
            (159, 771),
            (181, 719),
            (190, 706, 192, 705, 210, 705),
            (618, 705),
            (634, 705, 639, 715, 635, 730),
            (609, 796),
            (599, 810, 590, 811, 569, 811),
            (184, 811),
            (159, 811, 150, 792, 159, 771),
        ],
        gradient(160, 705, 170, 814, "ffe3b0", "e2a254"),
    )
    text(396, 774, "metrics_bin", 32, INK, MONO)
    text(391, 910, "Claude", 47, INK, SERIF, italic=True)
    show = ease(t, 2.65, 1.07)
    enter(show)
    arrow([(649, 586), (747, 586)], GREEN)
    # Unfold the compressed source as a concertina.
    u = ease(t, 3, 1.8)
    local(979, 605, 0, 0.67 + 0.33 * u)
    shadow(0, 150, 273, 47)
    for i in range(4):
        x = -198 + i * 99
        a = (1 - 2 * (i % 2)) * (26 - 13 * u)
        poly(
            [(x, -124 + a), (x + 99, -124 - a), (x + 99, 124 - a), (x, 124 + a)],
            WHITE if i % 2 else "f7e5c9",
        )
    box(-175, -72, 350, 140, WHITE, INK, 3, 7)
    text(0, -20, "score_item", 32, GREY, MONO)
    changed = ease(t, 8.05, 0.78)
    text(-29, 39, "(* x", 44, INK, MONO)
    text(49, 39, "x" if changed > 0.45 else "2", 44, GREEN if changed > 0.45 else RED, MONO, bold=True)
    text(76, 39, ")", 44, INK, MONO)
    line([(35, 52), (62, 52)], GREEN if changed > 0.45 else RED, 4)
    C.restore()
    text(982, 880, "74 of 321 B", 62, GREEN, SERIF, bold=True)
    text(982, 932, "compressed source", 31)
    finish(show)
    show = 0.79 + 0.21 * ease(t, 7.65, 1.5)
    enter(show, 0)
    arrow([(1217, 586), (1305, 586)], GREEN)
    shadow(1545, 814, 242, 49)
    u = ease(t, 8.4, 1.5)
    for i, (a, b, c) in enumerate(
        [(SAGE, GREEN, DARK), (SAND, "eaa647", "ad5a17"), (SAGE, "438876", GREEN)]
    ):
        slab(1547, 634 - i * (78 - 11 * u), 187, 89, 66, a, b, c)
    if t > 9.3:
        local(1704, 484, 0, 0.01 + 0.99 * ease(t, 9.3, 0.63))
        check(0, 0, 65)
        C.restore()
    finish(show)
    show = 0.87 * ease(t, 4.5, 0.9) + 0.13 * ease(t, 8.4, 0.88)
    enter(show)
    text(1450, 909, "110", 58, GREY, SERIF)
    arrow([(1515, 891), (1581, 891)], GREEN)
    text(1660, 910, "385", 61, GREEN, SERIF, bold=True)
    finish(show)


def shield(x, y, t):
    local(x, y, -0.04 + 0.05 * sin(t))
    shape = [(0, -145), (135, -94), (136, 59, 104, 108, 0, 171), (-104, 108, -136, 59, -135, -94)]
    poly(shape, gradient(-135, -120, 136, 168, "8bc1aa", GREEN, DARK), INK, 5)
    local(0, 0, 0, 0.86)
    poly(shape, None, SAGE, 3)
    C.restore()
    poly([(0, -123), (112, -81), (112, 36, 77, 93, 0, 143)], DARK, None)
    line([(-55, 1), (-11, 44), (65, -42)], WHITE, 16)
    C.restore()


def proof(t):
    title("A patch in the program’s own language", t)
    line([(846, 313), (846, 969)], HAIR, 1.8)
    label(465, 341, "MEMORY-SAFE RUST", GREEN)
    label(1362, 341, "ANTHROPIC’S RATTLE  +  AnTT", VIOLET)
    shadow(468, 783, 250, 46)
    for i, (a, b, c) in enumerate(
        [(SAGE, "53937e", GREEN), (SAND, "df9c48", GOLD), ("fbebd5", SAND, GOLD)]
    ):
        slab(465, 696 - 48 * i, 195, 78, 33, a, b, c)
    shield(467, 508 + 41 * (1 - ease(t, 1.25, 1.1)) + 5 * sin(1.65 * t), t)
    show = ease(t, 2.9, 0.78)
    enter(show)
    text(338, 853, "x * 2", 41, INK, MONO)
    arrow([(425, 838), (502, 838)], GREEN)
    text(605, 853, "x * x", 41, GREEN, MONO, bold=True)
    finish(show)
    text(465, 934, "<0.05% extra disk space", 40, GREEN, SERIF, italic=True)
    text(465, 984, "4.35–4.38 MB Rust benchmarks", 27, GREY)
    # A proof gate fails on the old theorem, then admits the corrected one.
    fits = ease(t, 9.65, 0.88)
    show = 0.45 + 0.55 * ease(t, 4.3, 1.2)
    enter(show)
    shadow(1369, 752, 369, 50)
    grid(970, 409, 790, 350)
    local(1370, 693)
    arch = [
        (-140, 30),
        (-140, -146),
        (-140, -337, 140, -337, 140, -146),
        (140, 30),
        (81, 30),
        (81, -146),
        (81, -253, -81, -253, -81, -146),
        (-81, 30),
    ]
    local(14, -13)
    poly(arch, VIOLET)
    C.restore()
    poly(arch, gradient(-120, -281, 121, -2, "efdcf6", "bba4d3", "936dae"), INK, 4)
    for side in [-1, 1]:
        hatch(side * 111 - 26, -134, 51, 159, VIOLET, 10, 0.45)
        box(side * 111 - 39, 6, 78, 28, LILAC, INK, 3, 4)
        box(side * 111 - 36, -152, 72, 20, LILAC, INK, 3, 4)
    poly([(-35, -294), (35, -294), (22, -235), (-22, -235)], SAND)
    text(0, -122, "AnTT", 40, VIOLET, SERIF, bold=True)
    C.restore()
    x = 1030 + 102 * ease(t, 6.3, 1.3) + 557 * fits
    y = 637 + 6 * sin(2 * t)
    col = GREEN if fits > 0.45 else RED
    poly([(x, y - 55), (x + 58, y), (x, y + 55), (x - 58, y)], SAGE if fits > 0.45 else BLUSH)
    poly([(x, y - 55), (x + 58, y), (x, y + 55)], col)
    line([(x - 58, y), (x, y + 17), (x + 58, y)], INK, 2)
    if t > 7.1:
        local(1482, 479, 0, 0.01 + 0.99 * ease(t, 7.1, 0.65))
        check(0, 0, 50, fits > 0.45)
        C.restore()
    text(1367, 848, "sum_window 10 ≡ " + ("385" if fits > 0.45 else "110"), 39, col, MONO)
    s = "Proof accepted" if fits > 0.45 else ("Rebuild blocked" if t > 7.1 else "Embedded theorem")
    text(1367, 937, s, 46, col if t > 7.1 else INK, SERIF, italic=True)
    finish(show)


ART = [intro, cell, chemistry, container, patch, proof]
# Anchor hand-choreographed motion to these recorded performances.
REFERENCE = [11.080104, 9.737792, 11.979833, 15.895250, 11.721188, 11.398375]


def frame(i, t, secs):
    global C
    surf = cr.ImageSurface(cr.FORMAT_RGB24, W, H)
    C = cr.Context(surf)
    C.set_antialias(cr.ANTIALIAS_BEST)
    C.set_line_join(cr.LINE_JOIN_ROUND)
    C.set_line_cap(cr.LINE_CAP_ROUND)
    C.set_source_surface(paper(), 0, 0)
    C.paint()
    masthead(t)
    ART[i](max(0, t) * REFERENCE[i] / secs)
    assert C.get_group_target() == surf, "Unbalanced diagram group"
    return surf


def previews(shots):
    for i, shot in enumerate(shots):
        s = shot["seconds"]
        frame(i, s / 2, s).write_to_png(f"previews/scene_{i + 1}.png")


def movie(shots, frames):
    output = WORK / "render.mp4"
    args = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgra",
        "-s",
        f"{W}x{H}",
        "-framerate",
        str(FPS),
        "-i",
        "-",
        "-i",
        WORK / "mix.wav",
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        "16",
        "-vf",
        "scale=out_color_matrix=bt709,format=yuv420p",
        "-colorspace",
        "bt709",
        "-color_trc",
        "bt709",
        "-color_primaries",
        "bt709",
        "-c:a",
        "aac",
        "-b:a",
        "224k",
        "-ar",
        str(SR),
        "-ac",
        "2",
        "-movflags",
        "+faststart",
        "-metadata",
        "title=" + SCRIPT["title"],
        "-metadata",
        "artist=" + SCRIPT["author"],
        output,
    ]
    with sp.Popen(args, stdin=sp.PIPE) as enc:
        for number in range(frames):
            now = number / FPS
            i = max([0] + [k for k, shot in enumerate(shots) if shot["start"] - PAUSE / 2 <= now])
            s = shots[i]["seconds"]
            t = now - shots[i]["start"]
            surf = frame(i, t, s)
            opacity = min(
                ease(t, -0.24, 0.40),
                1 - ease(t, s - 0.16, 0.39) if i < 5 else 1 - ease(t, s + 0.57, 0.73),
            )
            if opacity < 1:
                ink(PAPER, 1 - opacity)
                C.paint()
            enc.stdin.write(surf.get_data())
            if number % 150 == 0:
                print(f"{number}/{frames}", flush=True)
    if enc.returncode:
        raise RuntimeError("Encoding failed")
    output.replace(ROOT / "karyon_explainer.mp4")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previews-only", action="store_true")
    args = parser.parse_args()
    shots, frames = voices()
    previews(shots)
    if not args.previews_only:
        audio(shots, frames)
        movie(shots, frames)
