#!/usr/bin/env python3
"""
Visual-First Minimal Explainer Video for Self-Carrying Chromatin Containers & Karyon.
60 seconds, 1920x1080 @ 30fps, clean motion-graphics style with minimal text and bold diagrams.
"""

from __future__ import annotations

import math
import subprocess
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

W, H = 1920, 1080
FPS = 30
OUT_MP4 = Path(__file__).parent / "karyon_explainer.mp4"
PREVIEW_DIR = Path(__file__).parent / "previews"

# Clean studio palette (deep slate canvas + luminous editorial accents)
BG = (13, 17, 26)
CARD = (22, 28, 42)
CARD_ALT = (30, 38, 56)
LINE = (52, 65, 92)
INK = (244, 247, 252)
MUTED = (146, 160, 184)
BLUE = (88, 166, 255)
BLUE_DIM = (26, 52, 88)
TEAL = (52, 211, 153)
TEAL_DIM = (18, 66, 54)
AMBER = (251, 191, 36)
AMBER_DIM = (82, 58, 18)
RED = (248, 113, 113)
RED_DIM = (84, 28, 34)
PURPLE = (192, 132, 252)
PURPLE_DIM = (62, 34, 92)

FONT_SANS = "/usr/share/fonts/noto/NotoSans-Regular.ttf"
FONT_SANS_B = "/usr/share/fonts/noto/NotoSans-Bold.ttf"
FONT_MONO = "/usr/share/fonts/TTF/JetBrainsMonoNerdFont-Regular.ttf"
FONT_MONO_B = "/usr/share/fonts/TTF/JetBrainsMonoNerdFont-Bold.ttf"

_FC: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}


def F(path: str, size: int) -> ImageFont.FreeTypeFont:
    key = (path, size)
    if key not in _FC:
        _FC[key] = ImageFont.truetype(path, size)
    return _FC[key]


def clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def ease(x: float) -> float:
    t = clamp01(x)
    return 1.0 - (1.0 - t) ** 3


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * clamp01(t)


def mix(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    u = clamp01(t)
    return (
        int(c1[0] + (c2[0] - c1[0]) * u),
        int(c1[1] + (c2[1] - c1[1]) * u),
        int(c1[2] + (c2[2] - c1[2]) * u),
    )


def fade_c(col: tuple[int, int, int], a: float) -> tuple[int, int, int]:
    return mix(BG, col, a)


def centered(draw: ImageDraw.ImageDraw, cx: float, y: float, text: str, font: ImageFont.FreeTypeFont, fill: tuple[int, int, int]) -> None:
    bb = draw.textbbox((0, 0), text, font=font)
    tw = bb[2] - bb[0]
    draw.text((cx - tw / 2, y), text, font=font, fill=fill)


def draw_bg_grid(draw: ImageDraw.ImageDraw) -> None:
    for x in range(96, W, 96):
        draw.line([(x, 0), (x, H)], fill=(18, 24, 36), width=1)
    for y in range(96, H, 96):
        draw.line([(0, y), (W, y)], fill=(18, 24, 36), width=1)


def draw_top_bar(draw: ImageDraw.ImageDraw, tag: str, title: str, step_idx: int, total_steps: int, fade: float) -> None:
    # Minimal top tag + short punchy title + progress dots
    draw.text((96, 56), tag, font=F(FONT_MONO_B, 20), fill=fade_c(AMBER, fade))
    draw.text((96, 92), title, font=F(FONT_SANS_B, 52), fill=fade_c(INK, fade))
    for i in range(total_steps):
        cx = W - 96 - (total_steps - 1 - i) * 30
        cy = 84
        r = 7 if i == step_idx else 4
        col = TEAL if i == step_idx else (LINE if i > step_idx else BLUE)
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=fade_c(col, fade))


def arrow(draw: ImageDraw.ImageDraw, x0: float, y0: float, x1: float, y1: float, col: tuple[int, int, int], width: int = 6) -> None:
    draw.line([(x0, y0), (x1, y1)], fill=col, width=width)
    ang = math.atan2(y1 - y0, x1 - x0)
    hs = 18
    p1 = (x1 - hs * math.cos(ang - 0.45), y1 - hs * math.sin(ang - 0.45))
    p2 = (x1 - hs * math.cos(ang + 0.45), y1 - hs * math.sin(ang + 0.45))
    draw.polygon([(x1, y1), p1, p2], fill=col)


def draw_hexagon(draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float, rot: float, fill, outline, width: int = 4) -> list[tuple[float, float]]:
    pts = [(cx + r * math.cos(rot + k * math.pi / 3), cy + r * math.sin(rot + k * math.pi / 3)) for k in range(6)]
    draw.polygon(pts, fill=fill, outline=outline)
    for k in range(6):
        draw.line([pts[k], pts[(k + 1) % 6]], fill=outline, width=width)
    return pts


def draw_gear(draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float, rot: float, col: tuple[int, int, int], inner_col: tuple[int, int, int]) -> None:
    teeth = 8
    pts = []
    for k in range(teeth * 2):
        ang = rot + k * math.pi / teeth
        rad = r * (1.18 if k % 2 == 0 else 0.88)
        pts.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
    draw.polygon(pts, fill=col)
    draw.ellipse([cx - r * 0.42, cy - r * 0.42, cx + r * 0.42, cy + r * 0.42], fill=inner_col)


# ---------------------------------------------------------------------------
# Scene 1 (0–9s): The One-Way Compilation Cliff (Pure Visual Comparison)
# ---------------------------------------------------------------------------
def scene1_problem(draw: ImageDraw.ImageDraw, lt: float, dur: float) -> None:
    fade = min(ease(lt / 0.6), ease((dur - lt) / 0.6))
    draw_top_bar(draw, "01 · THE PROBLEM", "Binaries Forget Their Source", 0, 6, fade)

    # Top flow: Source Card -> One-Way Compile -> Locked Binary
    p1 = ease(lt / 0.9) * fade
    # Source card with stylized code lines (no real text clutter!)
    draw.rounded_rectangle([120, 240, 460, 490], radius=22, fill=fade_c(CARD, p1), outline=fade_c(TEAL, p1), width=3)
    centered(draw, 290, 265, "SOURCE", F(FONT_MONO_B, 24), fade_c(TEAL, p1))
    for i, w_bar in enumerate([220, 170, 250, 140, 210]):
        y = 320 + i * 28
        draw.rounded_rectangle([160, y, 160 + w_bar, y + 12], radius=6, fill=fade_c(TEAL_DIM if i % 2 else LINE, p1))

    # One-way arrow
    p2 = ease((lt - 0.8) / 0.9) * fade
    if p2 > 0.01:
        arrow(draw, 490, 365, 760, 365, fade_c(BLUE, p2), width=8)
        centered(draw, 625, 315, "AOT COMPILE", F(FONT_MONO_B, 20), fade_c(BLUE, p2))
        # Animated traveling dot
        dot_x = lerp(500, 745, (lt * 0.9) % 1.0)
        draw.ellipse([dot_x - 8, 357, dot_x + 8, 373], fill=fade_c(INK, p2))

    # Locked ELF Binary box
    p3 = ease((lt - 1.4) / 0.9) * fade
    if p3 > 0.01:
        draw.rounded_rectangle([790, 240, 1130, 490], radius=22, fill=fade_c(CARD_ALT, p3), outline=fade_c(RED, p3), width=3)
        centered(draw, 960, 265, "ELF BINARY", F(FONT_MONO_B, 24), fade_c(INK, p3))
        # Padlock icon
        draw.arc([922, 312, 998, 392], start=180, end=360, fill=fade_c(RED, p3), width=8)
        draw.rounded_rectangle([910, 352, 1010, 434], radius=14, fill=fade_c(RED_DIM, p3), outline=fade_c(RED, p3), width=4)
        draw.ellipse([950, 382, 970, 402], fill=fade_c(RED, p3))

    # Reverse arrow with big X (no going back)
    p4 = ease((lt - 2.3) / 0.8) * fade
    if p4 > 0.01:
        arrow(draw, 1160, 365, 1430, 365, fade_c(RED, p4), width=8)
        centered(draw, 1295, 315, "DISASSEMBLE?", F(FONT_MONO_B, 20), fade_c(RED, p4))
        # AI Agent node
        draw.rounded_rectangle([1460, 240, 1800, 490], radius=22, fill=fade_c(CARD, p4), outline=fade_c(AMBER, p4), width=3)
        centered(draw, 1630, 270, "AI AGENT", F(FONT_MONO_B, 24), fade_c(AMBER, p4))
        # Simple glowing robot/node emblem
        draw.rounded_rectangle([1565, 326, 1695, 418], radius=18, fill=fade_c(AMBER_DIM, p4), outline=fade_c(AMBER, p4), width=4)
        draw.ellipse([1595, 356, 1615, 376], fill=fade_c(AMBER, p4))
        draw.ellipse([1645, 356, 1665, 376], fill=fade_c(AMBER, p4))
        draw.line([(1605, 396), (1655, 396)], fill=fade_c(AMBER, p4), width=4)

    # Bottom visual bar chart: 14,306 tokens vs 202 tokens (71x!)
    p5 = ease((lt - 3.3) / 1.4) * fade
    if p5 > 0.01:
        draw.rounded_rectangle([120, 580, 1800, 960], radius=26, fill=fade_c(CARD, p5), outline=fade_c(LINE, p5), width=2)
        draw.text((170, 622), "CONTEXT COST  (240x240 Matrix Multiply)", font=F(FONT_MONO_B, 22), fill=fade_c(MUTED, p5))

        # Huge red bar
        red_w = int(lerp(0, 1260, ease((lt - 3.6) / 1.3)))
        draw.rounded_rectangle([170, 690, 170 + max(14, red_w), 770], radius=14, fill=fade_c(RED, p5))
        draw.text((195, 714), "x86_64 DISASSEMBLY", font=F(FONT_SANS_B, 26), fill=fade_c(BG, p5))
        draw.text((1460, 706), "14,306 tokens", font=F(FONT_MONO_B, 34), fill=fade_c(RED, p5))

        # Tiny green bar
        grn_w = int(lerp(0, 44, ease((lt - 4.4) / 0.8)))
        draw.rounded_rectangle([170, 825, 170 + max(14, grn_w), 905], radius=14, fill=fade_c(TEAL, p5))
        draw.text((240, 848), "CHROMATIN INDEX", font=F(FONT_SANS_B, 26), fill=fade_c(TEAL, p5))
        draw.text((620, 840), "202 tokens", font=F(FONT_MONO_B, 34), fill=fade_c(TEAL, p5))

        # Big 71x callout badge
        p_badge = ease((lt - 5.2) / 0.8) * fade
        if p_badge > 0.01:
            draw.rounded_rectangle([1420, 808, 1730, 916], radius=20, fill=fade_c(TEAL_DIM, p_badge), outline=fade_c(TEAL, p_badge), width=3)
            centered(draw, 1575, 834, "71x SMALLER", F(FONT_MONO_B, 34), fade_c(TEAL, p_badge))


# ---------------------------------------------------------------------------
# Scene 2 (9–20s): Biology — Cell Nucleus, Chromatin Folding, Unspool One Gene
# ---------------------------------------------------------------------------
def scene2_biology(draw: ImageDraw.ImageDraw, lt: float, dur: float) -> None:
    fade = min(ease(lt / 0.6), ease((dur - lt) / 0.6))
    draw_top_bar(draw, "02 · BIOLOGY", "Keep the Genome Inside. Unfold One Gene.", 1, 6, fade)

    # Outer eukaryotic cell membrane (large glowing rounded oval on left-center)
    cx, cy = 620, 600
    draw.ellipse([cx - 460, cy - 350, cx + 460, cy + 350], fill=fade_c((17, 25, 39), fade), outline=fade_c(BLUE, fade * 0.6), width=4)
    draw.text((210, 265), "CELL", font=F(FONT_MONO_B, 22), fill=fade_c(BLUE, fade * 0.8))

    # Nucleus circle inside the cell
    nx, ny, nr = 540, 600, 240
    draw.ellipse([nx - nr, ny - nr, nx + nr, ny + nr], fill=fade_c(CARD, fade), outline=fade_c(AMBER, fade), width=5)
    centered(draw, nx, ny - nr - 42, "NUCLEUS (CHROMATIN)", F(FONT_MONO_B, 22), fade_c(AMBER, fade))

    # 6 histone spools arranged in a ring inside nucleus; 5 stay dim/coiled, spool #0 opens!
    open_t = ease((lt - 2.2) / 1.8)
    for k in range(6):
        ang = -0.35 + k * (2 * math.pi / 6)
        sx = nx + 135 * math.cos(ang)
        sy = ny + 135 * math.sin(ang)
        is_active = (k == 0)
        if is_active:
            col = mix(LINE, TEAL, open_t)
            fill_c = mix(CARD_ALT, TEAL_DIM, open_t)
            pulse = 1.0 + 0.12 * math.sin(lt * 6) * open_t
            rad = int(38 * pulse)
        else:
            col = LINE
            fill_c = CARD_ALT
            rad = 34
        draw.ellipse([sx - rad, sy - rad, sx + rad, sy + rad], fill=fade_c(fill_c, fade), outline=fade_c(col, fade), width=4)
        # Coiled DNA ring around each histone
        draw.arc([sx - rad - 10, sy - rad - 10, sx + rad + 10, sy + rad + 10], start=20, end=300, fill=fade_c(AMBER if is_active else MUTED, fade * (1.0 if is_active else 0.45)), width=4)

    # Label on folded spools
    centered(draw, nx - 20, ny + 16, "95% FOLDED", F(FONT_MONO_B, 22), fade_c(MUTED, fade))

    # Unspooling glowing RNA/blueprint strand exiting nucleus -> Ribosome -> Protein Gear!
    if open_t > 0.05:
        start_x, start_y = nx + 160, ny - 55
        end_x = lerp(start_x, 1210, open_t)
        pts = []
        steps = 48
        for s in range(steps + 1):
            u = s / steps
            px = lerp(start_x, end_x, u)
            py = lerp(start_y, 540, u) + math.sin(u * 14 - lt * 8) * 18 * open_t
            pts.append((px, py))
        if len(pts) >= 2:
            draw.line(pts, fill=fade_c(TEAL, fade), width=7)
        centered(draw, 990, 468, "1 GENE UNFOLDED", F(FONT_MONO_B, 22), fade_c(TEAL, open_t * fade))

    # Right side: Ribosome -> Folded Native Machine (spinning gears!)
    p_rib = ease((lt - 4.0) / 1.0) * fade
    if p_rib > 0.01:
        draw.rounded_rectangle([1210, 410, 1480, 670], radius=28, fill=fade_c(CARD, p_rib), outline=fade_c(AMBER, p_rib), width=3)
        centered(draw, 1345, 442, "RIBOSOME", F(FONT_MONO_B, 22), fade_c(AMBER, p_rib))
        centered(draw, 1345, 480, "(Compiler)", F(FONT_SANS, 22), fade_c(MUTED, p_rib))
        draw_gear(draw, 1345, 582, 46, lt * 1.6, fade_c(AMBER, p_rib), fade_c(CARD, p_rib))

        arrow(draw, 1495, 540, 1585, 540, fade_c(BLUE, p_rib), width=7)

        draw.rounded_rectangle([1595, 410, 1840, 670], radius=28, fill=fade_c(BLUE_DIM, p_rib), outline=fade_c(BLUE, p_rib), width=4)
        centered(draw, 1718, 442, "PROTEIN", F(FONT_MONO_B, 22), fade_c(INK, p_rib))
        centered(draw, 1718, 480, "(Native Code)", F(FONT_SANS, 22), fade_c(BLUE, p_rib))
        draw_gear(draw, 1685, 584, 38, -lt * 3.0, fade_c(BLUE, p_rib), fade_c(BLUE_DIM, p_rib))
        draw_gear(draw, 1756, 560, 28, lt * 4.0, fade_c(TEAL, p_rib), fade_c(BLUE_DIM, p_rib))

    # Minimal bottom key
    p_bot = ease((lt - 5.5) / 0.8) * fade
    if p_bot > 0.01:
        centered(draw, W / 2, 985, "Don't reverse-engineer the machine. Carry the blueprint and rebuild fast.", F(FONT_SANS_B, 28), fade_c(INK, p_bot))


# ---------------------------------------------------------------------------
# Scene 3 (20–31s): Chemistry (Canonical Hash) + Coding Theory (Guardrails)
# ---------------------------------------------------------------------------
def scene3_chem_coding(draw: ImageDraw.ImageDraw, lt: float, dur: float) -> None:
    fade = min(ease(lt / 0.6), ease((dur - lt) / 0.6))
    draw_top_bar(draw, "03 · CHEMISTRY & CODING THEORY", "Canonical Identity & Error-Detecting Space", 2, 6, fade)

    # LEFT CARD: Chemistry / InChI -> Two rotated molecules -> 1 identical hash!
    draw.rounded_rectangle([96, 210, 924, 940], radius=26, fill=fade_c(CARD, fade), outline=fade_c(PURPLE, fade * 0.8), width=3)
    centered(draw, 510, 244, "CANONICAL HASH  (InChI)", F(FONT_MONO_B, 24), fade_c(PURPLE, fade))

    rot1 = 0.2 + math.sin(lt * 1.1) * 0.35
    rot2 = 1.4 - math.sin(lt * 1.1) * 0.35
    pts1 = draw_hexagon(draw, 310, 460, 95, rot1, fade_c(PURPLE_DIM, fade), fade_c(PURPLE, fade), 5)
    pts2 = draw_hexagon(draw, 710, 460, 95, rot2, fade_c(PURPLE_DIM, fade), fade_c(BLUE, fade), 5)
    # Highlight atom nodes with different variable names (x vs val)
    for k, (px, py) in enumerate(pts1):
        draw.ellipse([px - 12, py - 12, px + 12, py + 12], fill=fade_c(AMBER if k == 0 else PURPLE, fade))
    for k, (px, py) in enumerate(pts2):
        draw.ellipse([px - 12, py - 12, px + 12, py + 12], fill=fade_c(AMBER if k == 2 else BLUE, fade))
    centered(draw, 310, 580, "fn(x)", F(FONT_MONO_B, 26), fade_c(MUTED, fade))
    centered(draw, 710, 580, "fn(val)", F(FONT_MONO_B, 26), fade_c(MUTED, fade))

    # Converging arrows to ONE shared 256-bit hash pill
    p_conv = ease((lt - 1.6) / 1.0) * fade
    if p_conv > 0.01:
        arrow(draw, 350, 625, 470, 720, fade_c(PURPLE, p_conv), 6)
        arrow(draw, 670, 625, 550, 720, fade_c(BLUE, p_conv), 6)
        draw.rounded_rectangle([250, 735, 770, 835], radius=20, fill=fade_c(TEAL_DIM, p_conv), outline=fade_c(TEAL, p_conv), width=4)
        centered(draw, 510, 764, "SAME HASH  #360017ce", F(FONT_MONO_B, 30), fade_c(TEAL, p_conv))
        centered(draw, 510, 868, "Rename locals -> zero churn", F(FONT_SANS, 24), fade_c(MUTED, p_conv))

    # RIGHT CARD: Coding Theory -> Spaced valid orbs + red rejection space!
    draw.rounded_rectangle([996, 210, 1824, 940], radius=26, fill=fade_c(CARD, fade), outline=fade_c(TEAL, fade * 0.8), width=3)
    centered(draw, 1410, 244, "STATIC GUARDRAILS  (Code Distance)", F(FONT_MONO_B, 24), fade_c(TEAL, fade))

    orbs = [(1180, 440), (1410, 440), (1640, 440), (1295, 635), (1525, 635)]
    for i, (ox, oy) in enumerate(orbs):
        is_target = (i == 1)
        draw.ellipse([ox - 66, oy - 66, ox + 66, oy + 66],
                     fill=fade_c(TEAL_DIM if is_target else CARD_ALT, fade),
                     outline=fade_c(TEAL if is_target else LINE, fade), width=4)
        centered(draw, ox, oy - 14, "VALID" if is_target else f"P{i+1}", F(FONT_MONO_B, 20), fade_c(INK if is_target else MUTED, fade))

    # Animated stochastic slip bouncing into the empty rejection gap between orbs!
    slip_t = ease((lt - 2.0) / 1.8)
    bx = lerp(1410, 1525, slip_t) + math.sin(lt * 10) * 5
    by = lerp(440, 525, slip_t) + math.cos(lt * 9) * 5
    hit = slip_t > 0.65
    draw.ellipse([bx - 16, by - 16, bx + 16, by + 16], fill=fade_c(RED if hit else AMBER, fade))
    if hit:
        # Pulsing red rejection ring
        rr = 28 + 14 * abs(math.sin(lt * 7))
        draw.ellipse([bx - rr, by - rr, bx + rr, by + rr], outline=fade_c(RED, fade), width=4)

    p_rej = ease((lt - 3.6) / 0.8) * fade
    if p_rej > 0.01:
        draw.rounded_rectangle([1070, 735, 1750, 835], radius=20, fill=fade_c(RED_DIM, p_rej), outline=fade_c(RED, p_rej), width=3)
        centered(draw, 1410, 764, "CAUGHT STATICALLY  (0.24 ms)", F(FONT_MONO_B, 28), fade_c(INK, p_rej))
        centered(draw, 1410, 868, "Types + effects + immutability -> JSON repair", F(FONT_SANS, 24), fade_c(MUTED, p_rej))


# ---------------------------------------------------------------------------
# Scene 4 (31–43s): Dual-Plane Self-Carrying Chromatin Container (ELF64)
# ---------------------------------------------------------------------------
def scene4_elf(draw: ImageDraw.ImageDraw, lt: float, dur: float) -> None:
    fade = min(ease(lt / 0.6), ease((dur - lt) / 0.6))
    draw_top_bar(draw, "04 · ARCHITECTURE", "Self-Carrying Chromatin Container (ELF64)", 3, 6, fade)

    # Left: Bold ELF64 Container Block
    draw.rounded_rectangle([96, 210, 680, 950], radius=26, fill=fade_c(CARD, fade), outline=fade_c(INK, fade * 0.5), width=4)
    centered(draw, 388, 232, "ELF64 EXECUTABLE", F(FONT_MONO_B, 24), fade_c(INK, fade))

    # PT_LOAD box
    draw.rounded_rectangle([130, 290, 646, 480], radius=18, fill=fade_c(BLUE_DIM, fade), outline=fade_c(BLUE, fade), width=4)
    centered(draw, 388, 314, "PT_LOAD  (SHF_ALLOC)", F(FONT_MONO_B, 20), fade_c(BLUE, fade))
    for i, nm in enumerate([".text", ".rodata", ".data"]):
        sx = 152 + i * 160
        draw.rounded_rectangle([sx, 366, sx + 148, 452], radius=12, fill=fade_c(CARD, fade), outline=fade_c(BLUE, fade), width=2)
        centered(draw, sx + 74, 394, nm, F(FONT_MONO_B, 22), fade_c(INK, fade))

    # Non-ALLOC Chromatin Sections
    draw.rounded_rectangle([130, 520, 646, 916], radius=18, fill=fade_c(AMBER_DIM, fade * 0.8), outline=fade_c(AMBER, fade), width=4)
    centered(draw, 388, 540, "NON-ALLOC  (Addr 0x0)", F(FONT_MONO_B, 20), fade_c(AMBER, fade))
    secs = [
        (".karyon.idx", "Chromatin Index", AMBER),
        (".karyon.ast", "Per-Fn Slices (zstd)", TEAL),
        (".karyon.proof", "Proof Slices (AnTT)", PURPLE),
        (".karyon.prov", "SHF_ALLOC SHA-256", BLUE),
    ]
    for i, (nm, sub, col) in enumerate(secs):
        sy = 584 + i * 78
        draw.rounded_rectangle([152, sy, 624, sy + 64], radius=12, fill=fade_c(CARD, fade), outline=fade_c(col, fade), width=3)
        draw.text((174, sy + 16), nm, font=F(FONT_MONO_B, 22), fill=fade_c(col, fade))
        draw.text((386, sy + 18), sub, font=F(FONT_SANS, 20), fill=fade_c(MUTED, fade))

    # TOP RIGHT LANE: Runtime Execution (Kernel -> CPU -> 0 B RAM)
    p_rt = ease((lt - 1.0) / 0.9) * fade
    if p_rt > 0.01:
        arrow(draw, 695, 385, 880, 385, fade_c(BLUE, p_rt), 8)
        draw.rounded_rectangle([895, 290, 1290, 480], radius=22, fill=fade_c(CARD, p_rt), outline=fade_c(BLUE, p_rt), width=3)
        centered(draw, 1092, 336, "OS KERNEL", F(FONT_MONO_B, 26), fade_c(BLUE, p_rt))
        centered(draw, 1092, 392, "Loads PT_LOAD only", F(FONT_SANS, 24), fade_c(MUTED, p_rt))

        arrow(draw, 1305, 385, 1410, 385, fade_c(BLUE, p_rt), 8)
        draw.rounded_rectangle([1425, 290, 1824, 480], radius=22, fill=fade_c(TEAL_DIM, p_rt), outline=fade_c(TEAL, p_rt), width=4)
        centered(draw, 1625, 332, "0 B EXTRA RAM", F(FONT_MONO_B, 30), fade_c(TEAL, p_rt))
        centered(draw, 1625, 394, "Native AOT Speed", F(FONT_SANS_B, 24), fade_c(INK, p_rt))

    # Subtle divider
    draw.line([(720, 505), (1824, 505)], fill=fade_c(LINE, fade), width=2)

    # BOTTOM RIGHT LANE: Agent Lazy Unfold (pread 1 slice -> Rebuild v2)
    p_ag = ease((lt - 2.6) / 1.0) * fade
    if p_ag > 0.01:
        arrow(draw, 695, 690, 880, 690, fade_c(AMBER, p_ag), 8)
        # Animated slice packet flying from .karyon.ast to Agent!
        pkt_x = lerp(695, 875, (lt * 0.7) % 1.0)
        draw.rounded_rectangle([pkt_x - 14, 676, pkt_x + 14, 704], radius=6, fill=fade_c(TEAL, p_ag))

        draw.rounded_rectangle([895, 555, 1340, 870], radius=22, fill=fade_c(CARD, p_ag), outline=fade_c(AMBER, p_ag), width=3)
        centered(draw, 1118, 590, "AI AGENT", F(FONT_MONO_B, 28), fade_c(AMBER, p_ag))
        # Visual slice bar showing 1 slice lit out of 4
        for s in range(4):
            bx = 948 + s * 88
            lit = (s == 1)
            draw.rounded_rectangle([bx, 660, bx + 72, 728], radius=10,
                                   fill=fade_c(TEAL if lit else CARD_ALT, p_ag),
                                   outline=fade_c(TEAL if lit else LINE, p_ag), width=3)
        centered(draw, 1118, 760, "UNFOLD 1 SLICE", F(FONT_MONO_B, 24), fade_c(TEAL, p_ag))
        centered(draw, 1118, 804, "74 / 321 B  ·  0.04 ms pread", F(FONT_MONO, 20), fade_c(MUTED, p_ag))

        arrow(draw, 1355, 712, 1445, 712, fade_c(TEAL, p_ag), 8)
        draw.rounded_rectangle([1460, 555, 1824, 870], radius=22, fill=fade_c(AMBER_DIM, p_ag * 0.8), outline=fade_c(AMBER, p_ag), width=4)
        centered(draw, 1642, 608, "REBUILD", F(FONT_MONO_B, 30), fade_c(INK, p_ag))
        draw_gear(draw, 1642, 720, 48, lt * 2.2, fade_c(AMBER, p_ag), fade_c(CARD, p_ag))
        centered(draw, 1642, 804, "ELF v1  ->  ELF v2", F(FONT_MONO_B, 22), fade_c(TEAL, p_ag))


# ---------------------------------------------------------------------------
# Scene 5 (43–53s): Language-Agnostic — Karyon, Rust, Rattle + AnTT
# ---------------------------------------------------------------------------
def scene5_languages(draw: ImageDraw.ImageDraw, lt: float, dur: float) -> None:
    fade = min(ease(lt / 0.6), ease((dur - lt) / 0.6))
    draw_top_bar(draw, "05 · WORKS ACROSS LANGUAGES", "Agents Patch in the Binary's Native Language", 4, 6, fade)

    cards = [
        (96, "KARYON", "Reference Toy", BLUE, BLUE_DIM, "1.01x C Speed", "15.8x–70.8x < Disasm", 0.3),
        (686, "RUST", "Memory-Safe", TEAL, TEAL_DIM, "+0.05% Disk", "110 -> 385 (0 .rs files)", 1.5),
        (1276, "RATTLE + AnTT", "Proof-Carrying", PURPLE, PURPLE_DIM, "+0.06% Disk", "Live Proof-Gated Patch", 2.7),
    ]
    cw = 548
    for idx, (x0, title, sub, col, dim, stat1, stat2, delay) in enumerate(cards):
        p = ease((lt - delay) / 0.9) * fade
        if p <= 0.01:
            continue
        cx = x0 + cw / 2
        draw.rounded_rectangle([x0, 230, x0 + cw, 920], radius=28, fill=fade_c(CARD, p), outline=fade_c(col, p), width=4)
        centered(draw, cx, 272, title, F(FONT_MONO_B, 34), fade_c(col, p))
        centered(draw, cx, 326, sub, F(FONT_SANS, 26), fade_c(MUTED, p))

        # Big central custom graphic per card!
        gy = 510
        if idx == 0:
            # Speedometer gauge
            draw.arc([cx - 110, gy - 110, cx + 110, gy + 110], start=150, end=390, fill=fade_c(LINE, p), width=14)
            draw.arc([cx - 110, gy - 110, cx + 110, gy + 110], start=150, end=360, fill=fade_c(BLUE, p), width=14)
            ang = math.radians(lerp(160, 340, ease((lt - 0.8) / 1.4)))
            draw.line([(cx, gy), (cx + 84 * math.cos(ang), gy + 84 * math.sin(ang))], fill=fade_c(AMBER, p), width=7)
            draw.ellipse([cx - 12, gy - 12, cx + 12, gy + 12], fill=fade_c(INK, p))
        elif idx == 1:
            # Memory-safety shield emblem
            spts = [(cx, gy - 108), (cx + 96, gy - 66), (cx + 82, gy + 36), (cx, gy + 108), (cx - 82, gy + 36), (cx - 96, gy - 66)]
            draw.polygon(spts, fill=fade_c(TEAL_DIM, p), outline=fade_c(TEAL, p))
            for k in range(len(spts)):
                draw.line([spts[k], spts[(k + 1) % len(spts)]], fill=fade_c(TEAL, p), width=5)
            # Checkmark inside shield
            draw.line([(cx - 36, gy + 2), (cx - 8, gy + 34), (cx + 44, gy - 30)], fill=fade_c(TEAL, p), width=10)
        else:
            # Animated Proof Gate: red X (bad patch blocked) -> green Check (proved rebuild!)
            proved = lt > 6.2
            gcol = TEAL if proved else RED
            gdim = TEAL_DIM if proved else RED_DIM
            draw.ellipse([cx - 100, gy - 100, cx + 100, gy + 100], fill=fade_c(gdim, p), outline=fade_c(gcol, p), width=6)
            if not proved:
                draw.line([(cx - 42, gy - 42), (cx + 42, gy + 42)], fill=fade_c(RED, p), width=12)
                draw.line([(cx + 42, gy - 42), (cx - 42, gy + 42)], fill=fade_c(RED, p), width=12)
                centered(draw, cx, gy + 116, "BAD PATCH BLOCKED", F(FONT_MONO_B, 22), fade_c(RED, p))
            else:
                draw.line([(cx - 44, gy + 4), (cx - 10, gy + 40), (cx + 48, gy - 34)], fill=fade_c(TEAL, p), width=12)
                centered(draw, cx, gy + 116, "AnTT PROVED (271 ms)", F(FONT_MONO_B, 22), fade_c(TEAL, p))

        # Two crisp hero stats at bottom
        draw.rounded_rectangle([x0 + 44, 710, x0 + cw - 44, 786], radius=16, fill=fade_c(dim, p), outline=fade_c(col, p), width=2)
        centered(draw, cx, 732, stat1, F(FONT_MONO_B, 30), fade_c(INK, p))
        centered(draw, cx, 822, stat2, F(FONT_SANS_B, 24), fade_c(col, p))


# ---------------------------------------------------------------------------
# Scene 6 (53–60s): Clean Minimal Outro Emblem
# ---------------------------------------------------------------------------
def scene6_outro(draw: ImageDraw.ImageDraw, lt: float, dur: float) -> None:
    fade = min(ease(lt / 0.8), ease((dur - lt) / 0.8))
    cx, cy = W / 2, 360

    # Glowing ELF hexagon containing luminous chromatin helix!
    draw_hexagon(draw, cx, cy, 175, math.pi / 6 + math.sin(lt * 0.8) * 0.06, fade_c(CARD, fade), fade_c(BLUE, fade), 6)
    draw.ellipse([cx - 98, cy - 98, cx + 98, cy + 98], fill=fade_c(TEAL_DIM, fade), outline=fade_c(TEAL, fade), width=5)
    # Helix waves inside nucleus
    for phase, col in [(0.0, TEAL), (math.pi, AMBER)]:
        pts = [(cx - 64 + s * 4, cy + math.sin(s * 0.35 + lt * 3.5 + phase) * 32) for s in range(33)]
        draw.line(pts, fill=fade_c(col, fade), width=6)

    centered(draw, cx, 590, "Self-Carrying Chromatin Containers", F(FONT_SANS_B, 64), fade_c(INK, fade))
    centered(draw, cx, 682, "Beyond Human Ergonomics: Programming Languages in the Era of AI", F(FONT_SANS, 34), fade_c(MUTED, fade))

    p_url = ease((lt - 1.2) / 0.8) * fade
    if p_url > 0.01:
        draw.rounded_rectangle([cx - 310, 775, cx + 310, 855], radius=20, fill=fade_c(CARD, p_url), outline=fade_c(TEAL, p_url), width=3)
        centered(draw, cx, 798, "github.com/originsec/karyon", F(FONT_MONO_B, 30), fade_c(TEAL, p_url))


SCENES = [
    (0.0, 9.0, scene1_problem),
    (9.0, 20.0, scene2_biology),
    (20.0, 31.0, scene3_chem_coding),
    (31.0, 43.0, scene4_elf),
    (43.0, 53.0, scene5_languages),
    (53.0, 60.0, scene6_outro),
]
TOTAL_DUR = 60.0
TOTAL_FRAMES = int(TOTAL_DUR * FPS)


def render_frame(t: float) -> Image.Image:
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    draw_bg_grid(draw)
    for t0, t1, fn in SCENES:
        if t0 <= t < t1 or (t1 == TOTAL_DUR and t >= t1):
            fn(draw, t - t0, t1 - t0)
            break
    # Clean bottom progress hairline
    pw = int(W * clamp01(t / TOTAL_DUR))
    draw.rectangle([0, H - 6, pw, H], fill=TEAL)
    return img


def main() -> None:
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    # Save 6 visual inspection keyframes (middle of each scene)
    for idx, (t0, t1, _) in enumerate(SCENES, 1):
        t_mid = t0 + (t1 - t0) * 0.68
        render_frame(t_mid).save(PREVIEW_DIR / f"scene_{idx}.png")

    cmd = [
        "ffmpeg", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
        "-i", "-",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(OUT_MP4),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert proc.stdin is not None
    for fidx in range(TOTAL_FRAMES):
        if fidx % 300 == 0:
            print(f"Rendered {fidx}/{TOTAL_FRAMES} frames ({fidx/FPS:.1f}s)...", flush=True)
        img = render_frame(fidx / FPS)
        proc.stdin.write(img.tobytes())
    proc.stdin.close()
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"ffmpeg exited with {rc}")
    print(f"DONE -> {OUT_MP4} ({OUT_MP4.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
