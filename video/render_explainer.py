#!/usr/bin/env python3
"""Render a crisp 1080p 30fps animated explainer video for Karyon using Pillow + NumPy piped directly to ffmpeg."""

from __future__ import annotations

import math
import subprocess
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageFont

W, H = 1920, 1080
FPS = 30
TOTAL_SEC = 75
TOTAL_FRAMES = TOTAL_SEC * FPS

OUT_DIR = Path(__file__).resolve().parent
OUT_MP4 = OUT_DIR / "karyon_explainer.mp4"

# Palette (modern dark systems-editorial aesthetic)
BG = (11, 15, 23)
PANEL = (19, 25, 38)
PANEL_ALT = (24, 32, 49)
BORDER = (45, 58, 82)
INK = (238, 243, 250)
MUTED = (142, 158, 184)
BLUE = (59, 130, 246)
BLUE_SOFT = (30, 58, 110)
AMBER = (245, 158, 11)
AMBER_SOFT = (102, 64, 15)
TEAL = (20, 184, 166)
TEAL_SOFT = (17, 78, 76)
RED = (239, 68, 68)
RED_SOFT = (105, 30, 35)
GREEN = (34, 197, 94)
PURPLE = (168, 85, 247)

FONT_SANS = "/usr/share/fonts/liberation/LiberationSans-Regular.ttf"
FONT_SANS_B = "/usr/share/fonts/liberation/LiberationSans-Bold.ttf"
FONT_MONO = "/usr/share/fonts/TTF/JetBrainsMonoNerdFont-Regular.ttf"
FONT_MONO_B = "/usr/share/fonts/TTF/JetBrainsMonoNerdFont-Bold.ttf"

_font_cache: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}


def F(path: str, size: int) -> ImageFont.FreeTypeFont:
    key = (path, size)
    if key not in _font_cache:
        _font_cache[key] = ImageFont.truetype(path, size)
    return _font_cache[key]


def clamp01(x: float) -> float:
    return 0.0 if x < 0.0 else (1.0 if x > 1.0 else x)


def ease(x: float) -> float:
    x = clamp01(x)
    return x * x * (3.0 - 2.0 * x)


def ease_out(x: float) -> float:
    x = clamp01(x)
    return 1.0 - (1.0 - x) ** 3


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def mix_col(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = clamp01(t)
    return (int(lerp(c1[0], c2[0], t)), int(lerp(c1[1], c2[1], t)), int(lerp(c1[2], c2[2], t)))


def alpha_col(col: tuple[int, int, int], a: float, bg: tuple[int, int, int] = BG) -> tuple[int, int, int]:
    return mix_col(bg, col, a)


def draw_grid_bg(draw: ImageDraw.ImageDraw, t: float) -> None:
    # Subtle animated technical grid + top accent line
    step = 64
    shift = int((t * 8) % step)
    gc = (18, 24, 36)
    for x in range(-step + shift, W + step, step):
        draw.line([(x, 0), (x, H)], fill=gc, width=1)
    for y in range(0, H, step):
        draw.line([(0, y), (W, y)], fill=gc, width=1)


def draw_header(draw: ImageDraw.ImageDraw, tag: str, title: str, sec_idx: int, sec_total: int, fade: float) -> None:
    draw.rounded_rectangle([80, 46, 80 + 18 + len(tag) * 12, 82], radius=18, fill=alpha_col(BLUE_SOFT, fade), outline=alpha_col(BLUE, fade), width=2)
    draw.text((96, 53), tag, font=F(FONT_MONO_B, 19), fill=alpha_col(BLUE, fade))
    draw.text((80, 96), title, font=F(FONT_SANS_B, 46), fill=alpha_col(INK, fade))
    # Subtle progress indicator top-right
    px = W - 80 - sec_total * 28
    for i in range(sec_total):
        col = BLUE if i == sec_idx else (BORDER if i > sec_idx else TEAL)
        draw.rounded_rectangle([px + i * 28, 60, px + i * 28 + 20, 68], radius=4, fill=col)


def draw_footer(draw: ImageDraw.ImageDraw, caption: str, fade: float) -> None:
    draw.line([(80, H - 72), (W - 80, H - 72)], fill=BORDER, width=1)
    draw.text((80, H - 54), caption, font=F(FONT_SANS, 22), fill=alpha_col(MUTED, fade))
    draw.text((W - 430, H - 52), "Origin Technology  ·  Karyon", font=F(FONT_MONO, 19), fill=alpha_col(MUTED, fade * 0.8))


def arrow(draw: ImageDraw.ImageDraw, x1: float, y1: float, x2: float, y2: float, col: tuple[int, int, int], width: int = 4) -> None:
    draw.line([(x1, y1), (x2, y2)], fill=col, width=width)
    ang = math.atan2(y2 - y1, x2 - x1)
    hl = 14
    p1 = (x2 - hl * math.cos(ang - 0.45), y2 - hl * math.sin(ang - 0.45))
    p2 = (x2 - hl * math.cos(ang + 0.45), y2 - hl * math.sin(ang + 0.45))
    draw.polygon([(x2, y2), p1, p2], fill=col)


# ---------------- SCENES ----------------

def scene1_intro(draw: ImageDraw.ImageDraw, lt: float, dur: float) -> None:
    fade = min(ease(lt / 0.8), ease((dur - lt) / 0.7))
    # Big title card -> shifts up to reveal the Semantic Cliff problem
    p_shift = ease((lt - 1.8) / 1.0)
    ty = lerp(340, 110, p_shift)
    draw.text((120, ty - 42), "ORIGIN TECHNOLOGY  ·  SYSTEMS & AI RESEARCH", font=F(FONT_MONO_B, 22), fill=alpha_col(AMBER, fade))
    draw.text((120, ty), "KARYON", font=F(FONT_SANS_B, int(lerp(116, 78, p_shift))), fill=alpha_col(INK, fade))
    draw.text((120, ty + lerp(128, 92, p_shift)), "Self-Carrying Native Binaries for AI Agents", font=F(FONT_SANS, int(lerp(42, 34, p_shift))), fill=alpha_col(MUTED, fade))

    p_cards = ease((lt - 2.6) / 1.0) * fade
    if p_cards > 0.01:
        # Left card: Disassembly context explosion
        y0 = 330
        draw.rounded_rectangle([120, y0, 920, 770], radius=18, fill=alpha_col(PANEL, p_cards), outline=alpha_col(RED, p_cards * 0.8), width=2)
        draw.text((156, y0 + 28), "PROBLEM 1 · OPAQUE NATIVE BINARIES", font=F(FONT_MONO_B, 20), fill=alpha_col(RED, p_cards))
        draw.text((156, y0 + 66), "x86_64 Disassembly Explodes Context", font=F(FONT_SANS_B, 30), fill=alpha_col(INK, p_cards))
        # Animated surging bars
        b_prog = ease_out((lt - 3.3) / 1.6)
        bars = [
            ("Karyon inspect --agent", 202, TEAL),
            ("C source (matmul)", 514, BLUE),
            ("x86_64 disassembly", 14314, RED),
        ]
        for idx, (lbl, val, col) in enumerate(bars):
            by = y0 + 145 + idx * 92
            draw.text((156, by), lbl, font=F(FONT_MONO, 20), fill=alpha_col(INK, p_cards))
            max_w = 560
            # log-like visual scale so small bars are visible while 14423 dominates
            frac = (math.log10(val) / math.log10(16000)) ** 1.8
            bw = max(14, int(max_w * frac * b_prog))
            draw.rounded_rectangle([156, by + 32, 156 + bw, by + 64], radius=8, fill=alpha_col(col, p_cards))
            shown = int(val * b_prog)
            draw.text((156 + bw + 14, by + 34), f"{shown:,} BPE tok", font=F(FONT_MONO_B, 21), fill=alpha_col(col, p_cards))

        # Right card: Interpreted speed penalty
        draw.rounded_rectangle([980, y0, 1800, 770], radius=18, fill=alpha_col(PANEL, p_cards), outline=alpha_col(AMBER, p_cards * 0.8), width=2)
        draw.text((1016, y0 + 28), "PROBLEM 2 · INTERPRETED OVERHEAD", font=F(FONT_MONO_B, 20), fill=alpha_col(AMBER, p_cards))
        draw.text((1016, y0 + 66), "Keeping Source Costs 47x-800x Speed", font=F(FONT_SANS_B, 30), fill=alpha_col(INK, p_cards))
        rbars = [
            ("Karyon Tier 1 (LLVM AOT)", 1.86, TEAL),
            ("Node.js V8 (in-process)", 11.71, BLUE),
            ("Python 3 (scalar matmul)", 1488.78, AMBER),
        ]
        for idx, (lbl, val, col) in enumerate(rbars):
            by = y0 + 145 + idx * 92
            draw.text((1016, by), lbl, font=F(FONT_MONO, 20), fill=alpha_col(INK, p_cards))
            frac = (math.log10(val + 1.0) / math.log10(900.0)) ** 1.6
            bw = max(16, int(540 * frac * b_prog))
            draw.rounded_rectangle([1016, by + 32, 1016 + bw, by + 64], radius=8, fill=alpha_col(col, p_cards))
            draw.text((1016 + bw + 14, by + 34), f"{val * b_prog:.2f} ms", font=F(FONT_MONO_B, 21), fill=alpha_col(col, p_cards))

    p_q = ease((lt - 6.0) / 1.0) * fade
    if p_q > 0.01:
        draw.rounded_rectangle([240, 825, 1680, 930], radius=16, fill=alpha_col(BLUE_SOFT, p_q), outline=alpha_col(BLUE, p_q), width=2)
        draw.text((310, 858), "What if a native executable carried its own compact, lazily readable blueprint?", font=F(FONT_SANS_B, 33), fill=alpha_col(INK, p_q))


def scene2_biology(draw: ImageDraw.ImageDraw, lt: float, dur: float) -> None:
    fade = min(ease(lt / 0.7), ease((dur - lt) / 0.7))
    draw_header(draw, "DISCIPLINE 1 · MOLECULAR BIOLOGY", "Central Dogma Co-Packaging & Chromatin Folding", 1, 7, fade)

    # Left: Rotating DNA double helix -> one-way arrow -> folded protein machine
    draw.rounded_rectangle([80, 180, 930, 960], radius=18, fill=alpha_col(PANEL, fade), outline=alpha_col(BORDER, fade), width=2)
    draw.text((115, 208), "Crick's Central Dogma (1970): Information Flows One Way", font=F(FONT_SANS_B, 26), fill=alpha_col(TEAL, fade))
    draw.text((115, 246), "Sequence doesn't flow protein -> DNA. Cells co-package DNA inside.", font=F(FONT_SANS, 21), fill=alpha_col(MUTED, fade))

    # Draw animated DNA helix vertically on left half of box
    hx, hy0, hy1 = 270, 320, 880
    pts1, pts2 = [], []
    phase = lt * 2.2
    for i in range(44):
        u = i / 43.0
        y = lerp(hy0, hy1, u)
        ang = u * 4.5 * math.pi + phase
        x1 = hx + math.sin(ang) * 76
        x2 = hx - math.sin(ang) * 76
        pts1.append((x1, y))
        pts2.append((x2, y))
        if i % 3 == 0:
            rung_col = TEAL if math.cos(ang) > 0 else BLUE
            draw.line([(x1, y), (x2, y)], fill=alpha_col(rung_col, fade * 0.65), width=3)
    draw.line(pts1, fill=alpha_col(TEAL, fade), width=6)
    draw.line(pts2, fill=alpha_col(BLUE, fade), width=6)
    draw.text((170, 900), "Compact Blueprint (DNA)", font=F(FONT_MONO_B, 18), fill=alpha_col(TEAL, fade))

    # One-way arrow to folded protein
    arrow(draw, 385, 590, 545, 590, alpha_col(AMBER, fade), width=6)
    draw.text((396, 546), "Compile / Fold", font=F(FONT_MONO_B, 18), fill=alpha_col(AMBER, fade))
    draw.text((392, 610), "One-Way Only", font=F(FONT_MONO, 16), fill=alpha_col(RED, fade))

    # Folded protein blob (animated organic polygon)
    px, py = 748, 590
    p_pts = []
    for k in range(36):
        a = k * 2 * math.pi / 36
        r = 104 + 18 * math.sin(3 * a + lt * 1.4) + 12 * math.cos(5 * a - lt * 1.1)
        p_pts.append((px + r * math.cos(a), py + r * math.sin(a)))
    draw.polygon(p_pts, fill=alpha_col(BLUE_SOFT, fade), outline=alpha_col(BLUE, fade))
    draw.text((676, 564), "Folded Enzyme", font=F(FONT_SANS_B, 22), fill=alpha_col(INK, fade))
    draw.text((654, 596), "(Native Machine Code)", font=F(FONT_MONO, 16), fill=alpha_col(MUTED, fade))
    draw.text((618, 900), "Peak Execution Speed", font=F(FONT_MONO_B, 18), fill=alpha_col(BLUE, fade))

    # Right: Eukaryotic Chromatin Folding -> Lazy Single-Function Unfolding
    draw.rounded_rectangle([970, 180, 1840, 960], radius=18, fill=alpha_col(PANEL, fade), outline=alpha_col(BORDER, fade), width=2)
    draw.text((1005, 208), "Eukaryotic Chromatin (~2 Gya): Fold Almost Everything", font=F(FONT_SANS_B, 26), fill=alpha_col(AMBER, fade))
    draw.text((1005, 246), "Expose tiny regulatory indexes; unfold only the target gene.", font=F(FONT_SANS, 21), fill=alpha_col(MUTED, fade))

    unfold_p = ease((lt - 3.6) / 1.8)
    genes = [
        ("clamp", "#e08afccd", "78 B", False),
        ("score_item", "#360017ce", "74 B", True),
        ("sum_window", "#3cff5901", "96 B", False),
        ("main", "#32bfcf39", "73 B", False),
    ]
    cy = 315
    for name, hsh, sz, active in genes:
        if active:
            box_h = int(lerp(92, 235, unfold_p))
            col = AMBER if unfold_p > 0.1 else BORDER
            bg = alpha_col(AMBER_SOFT, fade * (0.35 + 0.55 * unfold_p))
        else:
            box_h = 88
            col = BORDER
            bg = alpha_col(PANEL_ALT, fade)
        draw.rounded_rectangle([1010, cy, 1800, cy + box_h], radius=14, fill=bg, outline=alpha_col(col, fade), width=2)
        badge = "OPEN (LAZILY UNFOLDED)" if (active and unfold_p > 0.5) else "FOLDED (zstd slice)"
        bcol = AMBER if (active and unfold_p > 0.5) else MUTED
        draw.text((1036, cy + 16), f"(sig {name} ... {hsh})", font=F(FONT_MONO_B, 21), fill=alpha_col(INK, fade))
        draw.text((1036, cy + 50), f"{badge}  ·  {sz} on disk", font=F(FONT_MONO, 17), fill=alpha_col(bcol, fade))
        if active and unfold_p > 0.35:
            a2 = ease((unfold_p - 0.35) / 0.65) * fade
            draw.rounded_rectangle([1036, cy + 92, 1774, cy + box_h - 16], radius=10, fill=alpha_col(BG, a2), outline=alpha_col(AMBER, a2), width=1)
            draw.text((1054, cy + 108), "(fn score_item ((x i64)) i64 ()", font=F(FONT_MONO, 19), fill=alpha_col(TEAL, a2))
            draw.text((1054, cy + 138), "  (pre (>= x 0)) (post (>= res 0))", font=F(FONT_MONO, 19), fill=alpha_col(MUTED, a2))
            draw.text((1054, cy + 168), "  (* x 2))   ; read 74 / 321 bytes!", font=F(FONT_MONO_B, 19), fill=alpha_col(AMBER, a2))
        cy += box_h + 18

    draw_footer(draw, "Karyon mirrors cells: .karyon.idx stays compact (0.04 ms read); unfold decompresses only one slice.", fade)


def scene3_chemistry(draw: ImageDraw.ImageDraw, lt: float, dur: float) -> None:
    fade = min(ease(lt / 0.7), ease((dur - lt) / 0.7))
    draw_header(draw, "DISCIPLINE 2 · COMPUTATIONAL CHEMISTRY", "InChI Canonicalization & Alpha-Normalized 256-Bit Hashing", 2, 7, fade)

    # Top two panels: differently named functions -> canonicalized slots -> identical hash
    draw.rounded_rectangle([80, 185, 860, 475], radius=16, fill=alpha_col(PANEL, fade), outline=alpha_col(BLUE, fade), width=2)
    draw.text((112, 210), "Version A (Original Variable Names)", font=F(FONT_MONO_B, 20), fill=alpha_col(BLUE, fade))
    draw.text((112, 255), "(fn scale ((x i64)) i64 ()", font=F(FONT_MONO, 24), fill=alpha_col(INK, fade))
    draw.text((112, 296), "  (let factor 2)", font=F(FONT_MONO, 24), fill=alpha_col(TEAL, fade))
    draw.text((112, 337), "  (* x factor))", font=F(FONT_MONO, 24), fill=alpha_col(INK, fade))
    draw.text((112, 415), "Human names: x, factor", font=F(FONT_SANS, 21), fill=alpha_col(MUTED, fade))

    draw.rounded_rectangle([1060, 185, 1840, 475], radius=16, fill=alpha_col(PANEL, fade), outline=alpha_col(PURPLE, fade), width=2)
    draw.text((1092, 210), "Version B (Renamed + Reformatted)", font=F(FONT_MONO_B, 20), fill=alpha_col(PURPLE, fade))
    draw.text((1092, 255), "(fn double_val ((input_num i64)) i64 ()", font=F(FONT_MONO, 23), fill=alpha_col(INK, fade))
    draw.text((1092, 296), "  (let multiplier 2)", font=F(FONT_MONO, 23), fill=alpha_col(AMBER, fade))
    draw.text((1092, 337), "  (* input_num multiplier))", font=F(FONT_MONO, 23), fill=alpha_col(INK, fade))
    draw.text((1092, 415), "Human names: input_num, multiplier", font=F(FONT_SANS, 21), fill=alpha_col(MUTED, fade))

    # Animated molecular hexagon icon between them
    cx, cy = 960, 330
    rot = lt * 0.7
    hex_pts = [(cx + 52 * math.cos(rot + k * math.pi / 3), cy + 52 * math.sin(rot + k * math.pi / 3)) for k in range(6)]
    draw.polygon(hex_pts, fill=alpha_col(TEAL_SOFT, fade), outline=alpha_col(TEAL, fade))
    draw.text((925, 318), "InChI", font=F(FONT_MONO_B, 22), fill=alpha_col(INK, fade))

    # Convergence arrows into canonical alpha-normalized form
    p_conv = ease((lt - 2.0) / 1.4) * fade
    if p_conv > 0.01:
        arrow(draw, 470, 475, 760, 565, alpha_col(BLUE, p_conv), width=5)
        arrow(draw, 1450, 475, 1160, 565, alpha_col(PURPLE, p_conv), width=5)
        draw.rounded_rectangle([320, 565, 1600, 745], radius=16, fill=alpha_col(TEAL_SOFT, p_conv), outline=alpha_col(TEAL, p_conv), width=3)
        draw.text((356, 588), "CANONICAL ALPHA-NORMALIZED FORM (Scope-Safe Positional Slots + Tarjan SCC Cycles)", font=F(FONT_MONO_B, 19), fill=alpha_col(TEAL, p_conv))
        draw.text((356, 632), "(fn (($0 i64)) i64 () (let $1 2) (* $0 $1))", font=F(FONT_MONO_B, 28), fill=alpha_col(INK, p_conv))
        draw.text((356, 686), "Identical 256-bit SHA-256 hash -> #7f49c1a0e8b2...  (renaming breaks NOTHING)", font=F(FONT_MONO, 21), fill=alpha_col(AMBER, p_conv))

    # Bottom callout: SELFIES lesson
    p_self = ease((lt - 5.2) / 1.2) * fade
    if p_self > 0.01:
        draw.rounded_rectangle([180, 790, 1740, 945], radius=16, fill=alpha_col(PANEL_ALT, p_self), outline=alpha_col(AMBER, p_self), width=2)
        draw.text((216, 814), "THE SELFIES LESSON: Don't Over-Constrain Syntax Into Verbosity", font=F(FONT_MONO_B, 21), fill=alpha_col(AMBER, p_self))
        draw.text((216, 852), "Instead of a bloated 100%-valid string encoding, Karyon pairs a small unambiguous S-expression grammar", font=F(FONT_SANS, 23), fill=alpha_col(INK, p_self))
        draw.text((216, 888), "(1,018 BPE tokens in SPEC.md) with a <1 ms deterministic static checker emitting structured JSON diagnostics.", font=F(FONT_SANS, 23), fill=alpha_col(MUTED, p_self))

    draw_footer(draw, "Inspired by IUPAC InChI & SELFIES (and Unison): hash semantics, not variable names or whitespace.", fade)


def scene4_coding_theory(draw: ImageDraw.ImageDraw, lt: float, dur: float) -> None:
    fade = min(ease(lt / 0.7), ease((dur - lt) / 0.7))
    draw_header(draw, "DISCIPLINE 3 · CODING THEORY", "Why Stochastic LLMs Need Code Distance (Static Error Detection)", 3, 7, fade)

    # Left box: Zero-redundancy dense code (distance = 1)
    draw.rounded_rectangle([80, 185, 920, 810], radius=18, fill=alpha_col(PANEL, fade), outline=alpha_col(RED, fade), width=2)
    draw.text((114, 212), "HYPER-DENSE CODE (Minimum Distance = 1)", font=F(FONT_MONO_B, 20), fill=alpha_col(RED, fade))
    draw.text((114, 248), "Zero redundancy -> single-token slip = DIFFERENT valid program", font=F(FONT_SANS, 21), fill=alpha_col(MUTED, fade))

    # Tightly packed touching circles
    centers_l = [(280, 440), (430, 440), (580, 440), (730, 440), (355, 570), (505, 570), (655, 570)]
    for i, (cx, cy) in enumerate(centers_l):
        col = BLUE if i == 1 else PANEL_ALT
        out = RED if i == 2 else BORDER
        draw.ellipse([cx - 72, cy - 72, cx + 72, cy + 72], fill=alpha_col(col, fade * 0.7), outline=alpha_col(out, fade), width=3)
        lbl = "Intended" if i == 1 else ("Wrong!" if i == 2 else f"Prog {i}")
        draw.text((cx - 38, cy - 10), lbl, font=F(FONT_MONO_B, 17), fill=alpha_col(INK, fade))

    # Animated jittering stochastic token landing silently in Wrong!
    wiggle = ease((lt - 2.0) / 1.8)
    tx = lerp(430, 565, wiggle) + math.sin(lt * 11) * 5
    ty = 440 + math.cos(lt * 9) * 8
    draw.ellipse([tx - 12, ty - 12, tx + 12, ty + 12], fill=alpha_col(AMBER, fade))
    if wiggle > 0.7:
        draw.rounded_rectangle([120, 695, 880, 775], radius=12, fill=alpha_col(RED_SOFT, fade), outline=alpha_col(RED, fade), width=2)
        draw.text((148, 722), "SILENT FAILURE: Compiles & runs with wrong answer!", font=F(FONT_MONO_B, 20), fill=alpha_col(INK, fade))

    # Right box: Karyon with static checks carving rejection gaps
    draw.rounded_rectangle([980, 185, 1840, 810], radius=18, fill=alpha_col(PANEL, fade), outline=alpha_col(TEAL, fade), width=2)
    draw.text((1014, 212), "KARYON STATIC CHECKS (Larger Code Distance)", font=F(FONT_MONO_B, 20), fill=alpha_col(TEAL, fade))
    draw.text((1014, 248), "Types + immutability + (alloc write io) carve rejection gaps", font=F(FONT_SANS, 21), fill=alpha_col(MUTED, fade))

    centers_r = [(1150, 420), (1410, 420), (1670, 420), (1280, 585), (1540, 585)]
    for i, (cx, cy) in enumerate(centers_r):
        col = TEAL_SOFT if i == 1 else PANEL_ALT
        draw.ellipse([cx - 60, cy - 60, cx + 60, cy + 60], fill=alpha_col(col, fade), outline=alpha_col(TEAL if i == 1 else BORDER, fade), width=3)
        draw.text((cx - 34, cy - 10), "Valid" if i == 1 else f"P{i}", font=F(FONT_MONO_B, 17), fill=alpha_col(INK, fade))

    # Stochastic slip lands in empty red gap between circles!
    tx2 = lerp(1410, 1545, wiggle) + math.sin(lt * 11) * 4
    ty2 = 420 + math.cos(lt * 9) * 6
    draw.ellipse([tx2 - 12, ty2 - 12, tx2 + 12, ty2 + 12], fill=alpha_col(RED if wiggle > 0.4 else AMBER, fade))
    if wiggle > 0.7:
        draw.rounded_rectangle([1014, 675, 1806, 782], radius=12, fill=alpha_col(BG, fade), outline=alpha_col(TEAL, fade), width=2)
        draw.text((1036, 692), '{"ok": false, "code": "E_EFFECT", "expected": "io"}', font=F(FONT_MONO_B, 19), fill=alpha_col(AMBER, fade))
        draw.text((1036, 732), "Caught in 0.237 ms -> deterministic JSON repair loop", font=F(FONT_SANS, 20), fill=alpha_col(TEAL, fade))

    # Bottom honest empirical bar (132-mutant exhaustive study)
    p_hon = ease((lt - 5.0) / 1.0) * fade
    if p_hon > 0.01:
        draw.rounded_rectangle([80, 845, 1840, 960], radius=14, fill=alpha_col(PANEL_ALT, p_hon), outline=alpha_col(BORDER, p_hon), width=2)
        draw.text((112, 868), "EXHAUSTIVE 132-MUTANT STUDY (Honest Boundary):", font=F(FONT_MONO_B, 20), fill=alpha_col(INK, p_hon))
        draw.text((112, 904), "Rule-violating (type/immut/eff): 75/75 (100%)   |   Structural slips: 2/13 (widen 2/2, set->let 0/6, swap 0/5)   |   Tier-0 contracts: 2/44", font=F(FONT_MONO, 18), fill=alpha_col(MUTED, p_hon))

    draw_footer(draw, "Static rules are error-detecting checks: they filter structural noise fast, while tests verify semantics.", fade)


def scene5_elf64(draw: ImageDraw.ImageDraw, lt: float, dur: float) -> None:
    fade = min(ease(lt / 0.7), ease((dur - lt) / 0.7))
    draw_header(draw, "BINARY ARCHITECTURE · ELF64", "Dual-Plane Self-Carrying Executable (Zero Runtime RAM Cost)", 4, 7, fade)

    # Left: ELF64 binary on disk
    bx0, by0, bx1, by1 = 80, 205, 760, 930
    draw.rounded_rectangle([bx0, by0, bx1, by1], radius=18, fill=alpha_col(PANEL, fade), outline=alpha_col(INK, fade * 0.6), width=3)
    draw.text((110, by0 + 18), "Self-Carrying ELF64 Binary on Disk (~18 KB)", font=F(FONT_SANS_B, 24), fill=alpha_col(INK, fade))

    # Header
    draw.rounded_rectangle([110, 270, 730, 326], radius=10, fill=alpha_col(PANEL_ALT, fade), outline=alpha_col(BORDER, fade), width=2)
    draw.text((140, 286), "ELF64 Header & Program Headers", font=F(FONT_MONO_B, 20), fill=alpha_col(MUTED, fade))

    # PT_LOAD group
    draw.rounded_rectangle([110, 348, 730, 540], radius=14, fill=alpha_col(BLUE_SOFT, fade * 0.6), outline=alpha_col(BLUE, fade), width=3)
    draw.text((130, 362), "PT_LOAD  (SHF_ALLOC = A · Mapped by Linux Kernel)", font=F(FONT_MONO_B, 18), fill=alpha_col(BLUE, fade))
    for i, (nm, desc) in enumerate([(".text", "x86_64 code"), (".rodata", "constants"), (".data", "globals")]):
        sx = 130 + i * 195
        draw.rounded_rectangle([sx, 405, sx + 180, 515], radius=10, fill=alpha_col(PANEL, fade), outline=alpha_col(BLUE, fade), width=2)
        draw.text((sx + 20, 426), nm, font=F(FONT_MONO_B, 22), fill=alpha_col(INK, fade))
        draw.text((sx + 20, 464), desc, font=F(FONT_SANS, 18), fill=alpha_col(MUTED, fade))

    # Non-ALLOC group
    draw.rounded_rectangle([110, 585, 730, 898], radius=14, fill=alpha_col(AMBER_SOFT, fade * 0.55), outline=alpha_col(AMBER, fade), width=3)
    draw.text((130, 600), "Non-ALLOC  (Addr 0x0 · Ignored by OS Loader)", font=F(FONT_MONO_B, 18), fill=alpha_col(AMBER, fade))
    secs = [
        (".karyon.idx", "Chromatin interface index · JSON · 854-1,325 B"),
        (".karyon.ast", "Per-fn zstd canonical AST slices · 384-622 B"),
        (".karyon.prov", "SHF_ALLOC SHA-256 + Merkle root · 541-546 B"),
    ]
    for i, (nm, desc) in enumerate(secs):
        sy = 640 + i * 82
        draw.rounded_rectangle([130, sy, 710, sy + 68], radius=10, fill=alpha_col(PANEL, fade), outline=alpha_col(AMBER, fade), width=2)
        draw.text((148, sy + 10), nm, font=F(FONT_MONO_B, 20), fill=alpha_col(AMBER, fade))
        draw.text((148, sy + 38), desc, font=F(FONT_SANS, 17), fill=alpha_col(MUTED, fade))

    # Right Top: Runtime Plane
    p_rt = ease((lt - 1.5) / 1.0) * fade
    if p_rt > 0.01:
        arrow(draw, 760, 434, 920, 434, alpha_col(BLUE, p_rt), width=6)
        draw.rounded_rectangle([925, 342, 1340, 522], radius=16, fill=alpha_col(PANEL, p_rt), outline=alpha_col(BLUE, p_rt), width=2)
        draw.text((955, 368), "OS Kernel Loader", font=F(FONT_SANS_B, 26), fill=alpha_col(BLUE, p_rt))
        draw.text((955, 412), "mmap() PT_LOAD only", font=F(FONT_MONO, 20), fill=alpha_col(INK, p_rt))
        draw.text((955, 454), "Skips 0x0 sections", font=F(FONT_SANS, 20), fill=alpha_col(MUTED, p_rt))

        arrow(draw, 1340, 434, 1435, 434, alpha_col(BLUE, p_rt), width=6)
        draw.rounded_rectangle([1440, 342, 1840, 522], radius=16, fill=alpha_col(BLUE_SOFT, p_rt), outline=alpha_col(BLUE, p_rt), width=2)
        draw.text((1470, 368), "Process Memory", font=F(FONT_SANS_B, 26), fill=alpha_col(INK, p_rt))
        draw.text((1470, 412), "0 B Karyon RAM", font=F(FONT_MONO_B, 22), fill=alpha_col(TEAL, p_rt))
        draw.text((1470, 454), "Delta: -0.05 to +0.13 ms", font=F(FONT_MONO, 18), fill=alpha_col(INK, p_rt))

    # Divider line between planes
    draw.line([(810, 574), (1840, 574)], fill=BORDER, width=2)
    draw.text((1565, 542), "Runtime Execution Plane", font=F(FONT_SANS, 18), fill=alpha_col(BLUE, fade))
    draw.text((1545, 584), "Inspection & Rebuild Plane", font=F(FONT_SANS, 18), fill=alpha_col(AMBER, fade))

    # Right Bottom: Agent Tooling Plane
    p_ag = ease((lt - 3.2) / 1.0) * fade
    if p_ag > 0.01:
        arrow(draw, 760, 748, 920, 748, alpha_col(AMBER, p_ag), width=6)
        draw.rounded_rectangle([925, 628, 1340, 868], radius=16, fill=alpha_col(PANEL, p_ag), outline=alpha_col(AMBER, p_ag), width=2)
        draw.text((955, 654), "AI Agent / CLI", font=F(FONT_SANS_B, 26), fill=alpha_col(AMBER, p_ag))
        draw.text((955, 700), "inspect --agent (0.04 ms)", font=F(FONT_MONO, 19), fill=alpha_col(INK, p_ag))
        draw.text((955, 736), "unfold 1 fn (0.04 ms)", font=F(FONT_MONO, 19), fill=alpha_col(INK, p_ag))
        draw.text((955, 772), "verify SHF_ALLOC SHA-256", font=F(FONT_MONO, 19), fill=alpha_col(TEAL, p_ag))
        draw.text((955, 816), "15.8x-70.8x smaller than disasm", font=F(FONT_SANS, 19), fill=alpha_col(MUTED, p_ag))

        arrow(draw, 1340, 748, 1435, 748, alpha_col(AMBER, p_ag), width=6)
        draw.rounded_rectangle([1440, 628, 1840, 868], radius=16, fill=alpha_col(AMBER_SOFT, p_ag), outline=alpha_col(AMBER, p_ag), width=2)
        draw.text((1470, 654), "Karyon Compiler", font=F(FONT_SANS_B, 26), fill=alpha_col(INK, p_ag))
        draw.text((1470, 700), "patch -> check (<1 ms)", font=F(FONT_MONO, 19), fill=alpha_col(INK, p_ag))
        draw.text((1470, 736), "LLVM AOT rebuild", font=F(FONT_MONO, 19), fill=alpha_col(INK, p_ag))
        draw.text((1470, 772), "Repack -> bin_v2", font=F(FONT_MONO_B, 19), fill=alpha_col(AMBER, p_ag))
        draw.text((1470, 816), "Offline binary-to-binary", font=F(FONT_SANS, 19), fill=alpha_col(MUTED, p_ag))

    draw_footer(draw, "Total disk growth: +2,000 to +2,712 B (GNU strip preserves; llvm-strip removes).", fade)


def scene6_agent_demo(draw: ImageDraw.ImageDraw, lt: float, dur: float) -> None:
    fade = min(ease(lt / 0.7), ease((dur - lt) / 0.7))
    draw_header(draw, "REAL LIVE EXPERIMENT · CLAUDE CODE", "Zero-Source Binary Rebuild: metrics_bin (110 -> 385)", 5, 7, fade)

    # Left terminal pane (typing through real observed steps)
    draw.rounded_rectangle([80, 180, 1210, 945], radius=16, fill=(10, 13, 20), outline=alpha_col(BORDER, fade), width=2)
    draw.rounded_rectangle([80, 180, 1210, 224], radius=16, fill=alpha_col(PANEL_ALT, fade))
    draw.text((110, 192), "claude-opus-5-6  |  /tmp/karyon_agent_demo  (NO .krn source files!)", font=F(FONT_MONO_B, 18), fill=alpha_col(MUTED, fade))

    steps = [
        (0.4, "$ ./metrics_bin", INK),
        (0.9, "110", TEAL),
        (1.6, "$ python3 karyon.py inspect --agent ./metrics_bin", INK),
        (2.2, "(idx metrics #0b41f81ef621", AMBER),
        (2.5, "  (sig clamp ((x i64) (lo i64) (hi i64)) i64 () ... #e08afccd)", MUTED),
        (2.8, "  (sig score_item ((x i64)) i64 () (pre (>= x 0)) ... #360017ce)", AMBER),
        (3.1, "  (sig sum_window ((n i64)) i64 () ... #3cff5901)", MUTED),
        (3.4, "  (sig main () i64 (io) #32bfcf39))", MUTED),
        (4.3, "$ python3 karyon.py unfold ./metrics_bin 360017ce", INK),
        (4.9, '-> read 74 / 321 compressed bytes (only score_item unfolded!)', TEAL),
        (5.3, "(fn score_item ((x i64)) i64 () ... (* x 2))", AMBER),
        (6.3, "$ python3 karyon.py patch ./metrics_bin 360017ce score_item.patch.krn -o metrics_v2", INK),
        (7.1, '{"ok": true, "merkle_root": "2b639de95e504b7f..."}', GREEN),
        (7.9, "$ python3 karyon.py verify ./metrics_v2 && ./metrics_v2", INK),
        (8.6, '{"ok": true, "alloc_sections_digest_ok": true}   ->   385', GREEN),
    ]
    y = 248
    for t_show, txt, col in steps:
        a = ease((lt - t_show) / 0.35) * fade
        if a > 0.01:
            draw.text((106, y), txt, font=F(FONT_MONO_B if col in (GREEN, AMBER, INK) else FONT_MONO, 19), fill=alpha_col(col, a))
        y += 44

    # Right pane: Transitive Merkle Dependency Propagation Graph
    draw.rounded_rectangle([1245, 180, 1840, 945], radius=16, fill=alpha_col(PANEL, fade), outline=alpha_col(BORDER, fade), width=2)
    draw.text((1278, 208), "Transitive Merkle Propagation", font=F(FONT_SANS_B, 26), fill=alpha_col(INK, fade))
    draw.text((1278, 246), "Observed automatically on patch:", font=F(FONT_SANS, 20), fill=alpha_col(MUTED, fade))

    patched = ease((lt - 6.8) / 0.8)
    nodes = [
        ("main", "#32bfcf39", "#42f59060", 1540, 345, True),
        ("sum_window", "#3cff5901", "#33adace0", 1540, 505, True),
        ("score_item", "#360017ce", "#12b4547e", 1390, 685, True),
        ("clamp", "#e08afccd", "#e08afccd", 1690, 685, False),
    ]
    # Edges
    arrow(draw, 1540, 392, 1540, 458, alpha_col(AMBER if patched > 0.5 else BORDER, fade), 4)
    arrow(draw, 1500, 552, 1410, 638, alpha_col(AMBER if patched > 0.5 else BORDER, fade), 4)
    arrow(draw, 1580, 552, 1670, 638, alpha_col(TEAL, fade), 4)

    for nm, h_old, h_new, nx, ny, changed in nodes:
        if changed and patched > 0.5:
            col = AMBER
            bg = alpha_col(AMBER_SOFT, fade)
            h_txt = h_new
            st = "UPDATED"
        elif not changed and patched > 0.5:
            col = GREEN
            bg = alpha_col(TEAL_SOFT, fade)
            h_txt = h_old
            st = "UNCHANGED"
        else:
            col = BLUE
            bg = alpha_col(PANEL_ALT, fade)
            h_txt = h_old
            st = "INITIAL"
        draw.rounded_rectangle([nx - 122, ny - 46, nx + 122, ny + 46], radius=14, fill=bg, outline=alpha_col(col, fade), width=3)
        draw.text((nx - 102, ny - 34), nm, font=F(FONT_MONO_B, 21), fill=alpha_col(INK, fade))
        draw.text((nx - 102, ny - 4), h_txt, font=F(FONT_MONO, 18), fill=alpha_col(col, fade))
        draw.text((nx - 102, ny + 20), st, font=F(FONT_MONO_B, 14), fill=alpha_col(MUTED if st == "INITIAL" else col, fade))

    # Bonus Task 2 box
    p_t2 = ease((lt - 8.2) / 0.8) * fade
    if p_t2 > 0.01:
        draw.rounded_rectangle([1275, 775, 1810, 915], radius=12, fill=alpha_col(TEAL_SOFT, p_t2), outline=alpha_col(TEAL, p_t2), width=2)
        draw.text((1298, 794), "Task 2: Zero-Shot Synthesis", font=F(FONT_SANS_B, 22), fill=alpha_col(TEAL, p_t2))
        draw.text((1298, 830), "Wrote coprime.krn from SPEC.md on 1st try!", font=F(FONT_SANS, 19), fill=alpha_col(INK, p_t2))
        draw.text((1298, 864), "./coprime_bin -> 24463 (exact ground truth)", font=F(FONT_MONO_B, 18), fill=alpha_col(AMBER, p_t2))

    draw_footer(draw, "Single-model feasibility run: 6 shell invocations, 0 compiler errors, full SHF_ALLOC verification.", fade)


def scene7_results_closing(draw: ImageDraw.ImageDraw, lt: float, dur: float) -> None:
    fade = min(ease(lt / 0.7), ease((dur - lt) / 0.5))
    draw_header(draw, "BENCHMARKS & MULTIDISCIPLINARY OUTLOOK", "C-Parity Speed, Honest Trade-Offs, and the Path Forward", 6, 7, fade)

    # Top row: 3 crisp kernel cards
    kernels = [
        ("sieve (N=5M)", "6.68 ms", "6.41 ms C -O3", "1.04x of C · 47x vs Py3", TEAL),
        ("mandelbrot (800x800)", "39.94 ms", "43.26 ms C -O3", "0.92x of C (FMA) · 50x vs Py3", BLUE),
        ("matmul (240x240)", "1.86 ms", "1.84 ms C -O3", "1.01x of C · 800x vs Py3", AMBER),
    ]
    b_p = ease_out((lt - 0.5) / 1.2) * fade
    for i, (nm, k_t, c_t, sub, col) in enumerate(kernels):
        x0 = 80 + i * 600
        draw.rounded_rectangle([x0, 195, x0 + 560, 415], radius=16, fill=alpha_col(PANEL, fade), outline=alpha_col(col, fade), width=2)
        draw.text((x0 + 28, 220), nm, font=F(FONT_MONO_B, 22), fill=alpha_col(MUTED, fade))
        draw.text((x0 + 28, 262), k_t, font=F(FONT_SANS_B, 56), fill=alpha_col(col, b_p))
        draw.text((x0 + 28, 336), f"vs. {c_t}", font=F(FONT_MONO, 20), fill=alpha_col(INK, fade))
        draw.text((x0 + 28, 368), sub, font=F(FONT_SANS, 20), fill=alpha_col(MUTED, fade))

    # Honest caveats strip
    draw.rounded_rectangle([80, 445, 1840, 560], radius=14, fill=alpha_col(PANEL_ALT, fade), outline=alpha_col(BORDER, fade), width=2)
    draw.text((112, 468), "HONEST LIMITATIONS:", font=F(FONT_MONO_B, 20), fill=alpha_col(AMBER, fade))
    draw.text((112, 504), "Not memory-safe yet (unchecked buffers)  ·  Mainstream BPE penalizes S-expr source  ·  Next: affine buffers + C/Rust self-carrying containers", font=F(FONT_SANS, 22), fill=alpha_col(INK, fade))

    # Strong multidisciplinary closing quote
    p_end = ease((lt - 2.2) / 1.2) * fade
    if p_end > 0.01:
        draw.rounded_rectangle([80, 600, 1840, 935], radius=20, fill=alpha_col(BLUE_SOFT, p_end), outline=alpha_col(BLUE, p_end), width=3)
        draw.text((130, 640), "Four billion years of evolution point to one durable pattern:", font=F(FONT_SANS_B, 34), fill=alpha_col(AMBER, p_end))
        draw.text((130, 700), "Don't tinker with the folded-up machine. Carry the compressed genome", font=F(FONT_SANS_B, 36), fill=alpha_col(INK, p_end))
        draw.text((130, 752), "inside the cell, keep most of it folded away until needed, and rebuild", font=F(FONT_SANS_B, 36), fill=alpha_col(INK, p_end))
        draw.text((130, 804), "fast native machinery straight from the nucleus.", font=F(FONT_SANS_B, 36), fill=alpha_col(TEAL, p_end))
        draw.text((130, 874), "github.com/originsec/karyon   ·   David Kaplan   ·   Origin Technology", font=F(FONT_MONO_B, 22), fill=alpha_col(MUTED, p_end))


SCENES = [
    (0.0, 9.0, scene1_intro),
    (9.0, 21.0, scene2_biology),
    (21.0, 33.0, scene3_chemistry),
    (33.0, 45.0, scene4_coding_theory),
    (45.0, 57.0, scene5_elf64),
    (57.0, 68.0, scene6_agent_demo),
    (68.0, 75.0, scene7_results_closing),
]


def main() -> None:
    cmd = [
        "ffmpeg", "-y",
        "-f", "rawvideo",
        "-vcodec", "rawvideo",
        "-s", f"{W}x{H}",
        "-pix_fmt", "rgb24",
        "-r", str(FPS),
        "-i", "-",
        "-an",
        "-vcodec", "libx264",
        "-pix_fmt", "yuv420p",
        "-crf", "20",
        "-preset", "medium",
        "-movflags", "+faststart",
        str(OUT_MP4),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None

    for fidx in range(TOTAL_FRAMES):
        t = fidx / FPS
        img = Image.new("RGB", (W, H), BG)
        draw = ImageDraw.Draw(img)
        draw_grid_bg(draw, t)
        for s0, s1, fn in SCENES:
            if s0 <= t < s1:
                fn(draw, t - s0, s1 - s0)
                break
        proc.stdin.write(img.tobytes())
        if fidx % 300 == 0:
            print(f"Rendered {fidx}/{TOTAL_FRAMES} frames ({t:.1f}s)...", flush=True)

    proc.stdin.close()
    err = proc.stderr.read().decode("utf-8", "replace")
    ret = proc.wait()
    if ret != 0:
        raise RuntimeError(f"ffmpeg failed ({ret}): {err[-800:]}")
    print(f"DONE -> {OUT_MP4} ({OUT_MP4.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
