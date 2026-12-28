#!/usr/bin/env python3
"""Render blog_humanized.md into a crisp, self-contained technical editorial HTML page
with expandable <details> explainers and the real browser Karyon -> WebAssembly playground."""

import html
import os
import re
from pathlib import Path

D = Path(__file__).resolve().parent
IN_MD = D / "blog_humanized.md"
OUT_HTML = Path(os.environ.get("KARYON_BLOG_OUTPUT", D / "blog.html"))


def inline_md(text: str) -> str:
    codes: list[str] = []

    def stash_code(m: re.Match) -> str:
        codes.append(f"<code>{html.escape(m.group(1))}</code>")
        return f"\x00CODE{len(codes)-1}\x00"

    s = re.sub(r"`([^`]+)`", stash_code, text)
    # Clean basic inline math expressions ($...$) cleanly into readable HTML
    s = s.replace(r"2 \sum_{i=1}^{10} i", "2 &times; (1 + &hellip; + 10)")
    s = s.replace(r"\sum_{i=1}^{10} i^2", "1&sup2; + &hellip; + 10&sup2;")
    s = s.replace(r"$N=5\times 10^6$", "N = 5,000,000")
    s = s.replace(r"$800\times 800$", "800&times;800")
    s = s.replace(r"$240\times 240$", "240&times;240")
    s = s.replace(r"$N=15$", "N = 15")
    s = s.replace(r"$N=30$", "N = 30")
    s = s.replace(r"$N=3$", "N = 3")
    s = s.replace(r"$N=5$", "N = 5")
    s = s.replace(r"$(a, b)$", "(a, b)")
    s = s.replace(r"$1 \le a, b \le 200$", "1 &le; a, b &le; 200")
    s = s.replace("$", "")

    # Protect already-converted entities temporarily? Better: escape raw first, then restore our small set
    s = html.escape(s)
    for ent in ["&times;", "&hellip;", "&sup2;", "&le;"]:
        s = s.replace(html.escape(ent), ent)

    s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2" target="_blank" rel="noopener">\1</a>', s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", s)
    for idx, c in enumerate(codes):
        s = s.replace(f"\x00CODE{idx}\x00", c)
    return s


def render_table(block: str) -> str:
    lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
    rows = [[cell.strip() for cell in ln.strip("|").split("|")] for ln in lines]
    header = rows[0]
    align_row = rows[1] if len(rows) > 1 else []
    aligns = []
    for a in align_row:
        if a.endswith(":") and not a.startswith(":"):
            aligns.append("right")
        elif a.startswith(":") and a.endswith(":"):
            aligns.append("center")
        else:
            aligns.append("left")
    body = rows[2:]
    out = ['<div class="table-wrap"><table><thead><tr>']
    for i, h in enumerate(header):
        al = aligns[i] if i < len(aligns) else "left"
        out.append(f'<th style="text-align:{al}">{inline_md(h)}</th>')
    out.append("</tr></thead><tbody>")
    for r in body:
        out.append("<tr>")
        for i, cell in enumerate(r):
            al = aligns[i] if i < len(aligns) else "left"
            out.append(f'<td style="text-align:{al}">{inline_md(cell)}</td>')
        out.append("</tr>")
    out.append("</tbody></table></div>")
    return "".join(out)


def highlight_karyon_html(code: str, lang: str) -> str:
    if lang not in ("karyon", "pseudocode"):
        return html.escape(code)
    pat = (
        r'(;[^\n]*|//[^\n]*|"(?:\\.|[^"\\])*"|#[0-9a-fA-F]{6,64}\b|'
        r'\b(?:mod|fn|extern|idx-rust|idx-rattle|idx|sig|libs|pre|post|requires|ensures|'
        r'let|mut|set|if|else|while|for|in|step|do|ret|return)\b|'
        r'\b(?:i64|f64|u8|bool|void|buf_u8|buf_f64|cstr)\b|'
        r'\b(?:alloc|write|io|net)\b|'
        r'\b(?:new_u8|new_f64|free|get|put|print_i64|print_f64|i2f|f2i|i2u8|u82i|neg)\b|'
        r'\b(?:true|false|res)\b|'
        r'(?<![A-Za-z0-9_])-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b)'
    )
    kw = {"mod","fn","extern","idx","idx-rust","idx-rattle","sig","libs","pre","post","requires","ensures","let","mut","set","if","else","while","for","in","step","do","ret","return"}
    ty = {"i64","f64","u8","bool","void","buf_u8","buf_f64","cstr"}
    ef = {"alloc","write","io","net"}
    bi = {"new_u8","new_f64","free","get","put","print_i64","print_f64","i2f","f2i","i2u8","u82i","neg"}
    out = []
    pos = 0
    for m in re.finditer(pat, code):
        if m.start() > pos:
            out.append(html.escape(code[pos:m.start()]))
        tok = m.group(0)
        esc = html.escape(tok)
        if tok.startswith(";") or tok.startswith("//"):
            col = "#8b949e"
        elif tok.startswith('"'):
            col = "#a5d6ff"
        elif tok.startswith("#"):
            col = "#79c0ff"
        elif tok in kw:
            col = "#ff7b72"
        elif tok in ty:
            col = "#d2a8ff"
        elif tok in ef:
            col = "#7ee787"
        elif tok in bi:
            col = "#79c0ff"
        elif tok == "res":
            col = "#ffa657"
        else:
            col = "#79c0ff"
        out.append(f'<span style="color:{col}">{esc}</span>')
        pos = m.end()
    if pos < len(code):
        out.append(html.escape(code[pos:]))
    return "".join(out)


def md_to_html(body: str) -> str:
    blocks = [b.strip("\n") for b in re.split(r"(```.*?```)|\n\n+", body, flags=re.S) if b and b.strip()]
    out: list[str] = []
    for b in blocks:
        if b.startswith("<details") or b.startswith("</details"):
            # Handle <details>\n<summary>...</summary> cleanly
            out.append(b)
            continue
        if b.startswith("<summary"):
            out.append(b)
            continue
        m_img = re.fullmatch(r"!\[([^\]]*)\]\(([^)]+)\)", b.strip())
        if m_img:
            alt_txt, img_src = html.escape(m_img.group(1)), html.escape(m_img.group(2))
            cap_html = f'<figcaption style="margin-top:8px;font-size:13px;color:var(--muted);text-align:center;">{alt_txt}</figcaption>' if alt_txt else ""
            out.append(f'<figure style="margin:24px 0;padding:10px;background:#fff8f2;border:1px solid var(--border);border-radius:10px;"><img src="{img_src}" alt="{alt_txt}" style="width:100%;height:auto;display:block;border-radius:6px;">{cap_html}</figure>')
            continue
        if b.startswith("```"):
            m = re.match(r"```([a-zA-Z0-9_-]*)\n(.*?)\n?```$", b, re.S)
            lang = m.group(1) if m else ""
            code = m.group(2) if m else b.strip("`")
            badge = f'<span class="code-lang">{html.escape(lang)}</span>' if lang else ""
            out.append(f'<div class="code-block">{badge}<pre><code>{highlight_karyon_html(code, lang)}</code></pre></div>')
            continue
        if b.startswith("### "):
            out.append(f"<h3>{inline_md(b[4:].strip())}</h3>")
            continue
        if b.startswith("## "):
            out.append(f"<h2>{inline_md(b[3:].strip())}</h2>")
            continue
        if b.startswith("# "):
            out.append(f"<h1>{inline_md(b[2:].strip())}</h1>")
            continue
        if b.startswith("|") and "\n|" in b:
            out.append(render_table(b))
            continue
        lines = b.splitlines()
        if all(re.match(r"^(\* |- )", ln) for ln in lines):
            items = "".join(f"<li>{inline_md(re.sub(r'^(\* |- )', '', ln))}</li>" for ln in lines)
            out.append(f"<ul>{items}</ul>")
            continue
        if all(re.match(r"^\d+\. ", ln) for ln in lines):
            items = "".join(f"<li>{inline_md(re.sub(r'^\d+\. ', '', ln))}</li>" for ln in lines)
            out.append(f"<ol>{items}</ol>")
            continue
        if b.startswith(">"):
            inner = " ".join(ln.lstrip("> ").strip() for ln in lines)
            out.append(f"<blockquote><p>{inline_md(inner)}</p></blockquote>")
            continue
        out.append(f"<p>{inline_md(' '.join(lines))}</p>")
    return "\n".join(out)


def main() -> None:
    raw = IN_MD.read_text(encoding="utf-8")
    m = re.match(r"---\n(.*?)\n---\n(.*)", raw, re.S)
    assert m, "Missing frontmatter"
    fm_raw, body = m.groups()
    meta: dict[str, str] = {}
    for ln in fm_raw.splitlines():
        if ":" in ln:
            k, v = ln.split(":", 1)
            meta[k.strip()] = v.strip().strip('"').strip("'")

    title = meta.get("title", "Karyon")
    subtitle = meta.get("subtitle", "")
    author = meta.get("author", "David Kaplan")
    date = meta.get("date", "2026-12-27")
    article_html = md_to_html(body)
    pg_js = (D / "playground.js").read_text(encoding="utf-8")

    playground_widget = '<section class="kdbg" id="karyon-playground" aria-label="Karyon binary debugger"></section>'
    anchor = "<h2>The Empirical Numbers</h2>"
    if anchor in article_html:
        article_html = article_html.replace(anchor, playground_widget + "\n" + anchor, 1)
    else:
        article_html += playground_widget

    pg_boot = "<script>\n" + pg_js + "\n</script>" + r"""
<script>
(() => {
"use strict";
"use strict";
const debuggerWindow = `
<style>
.kdbg {
  --bg:#0e1117; --bar:#151a23; --line:#1c2330; --edge:#303a49; --fg:#e6edf3;
  --dim:#8b949e; --blue:#58a6ff; --amber:#e3a857; --green:#3fb950; --purple:#bc8cff; --red:#f85149;
  display:block; container-type:inline-size; color-scheme:dark; isolation:isolate;
  width:100%; min-width:0; margin:28px auto; border:1px solid #374253; border-radius:5px;
  background:var(--bg); color:var(--fg); overflow:hidden; text-align:left;
  font:11.5px/1.35 'JetBrains Mono','Cascadia Mono','SF Mono','Consolas','Liberation Mono',monospace;
  font-variant-numeric:tabular-nums; font-variant-ligatures:none; letter-spacing:0;
}
.kdbg.wide {
  position:relative; left:50%; transform:translateX(-50%);
  width:calc(100vw - 48px); max-width:calc(100vw - 48px); margin:28px 0;
  box-shadow:0 14px 36px rgba(20, 18, 16, 0.18);
}
@media (max-width:640px) {
  .kdbg.wide { width:calc(100vw - 16px); max-width:calc(100vw - 16px); }
}
.kdbg * { box-sizing:border-box; scrollbar-width:thin; scrollbar-color:#344156 var(--bg) }
.kdbg [hidden] { display:none!important }
.kdbg ::selection { background:#25558a; color:white }
.kdbg :is(button,select,input,textarea) {
  color:inherit; font:inherit; letter-spacing:inherit; border:0; margin:0; padding:0;
  background:transparent; border-radius:0; outline:none; text-transform:none;
}
.kdbg :is(button,select) {
  cursor:pointer; white-space:nowrap; padding:4px 7px; background:#1a222e;
  border:1px solid var(--edge); border-radius:3px; vertical-align:middle;
}
.kdbg button:not([data-jump]):hover:enabled, .kdbg select:hover { color:white; background:#26354b; border-color:#526278 }
.kdbg :focus-visible { outline:1px solid var(--blue); outline-offset:-1px }
.kdbg :disabled { opacity:.48; cursor:default }
.kdbg input::placeholder,.kdbg textarea::placeholder { color:var(--dim) }
.kdbg svg { display:inline-block; width:13px; height:13px; vertical-align:-2px; margin-right:5px; fill:none; stroke:currentColor; stroke-width:1.6 }
.kdbg .dim { color:var(--dim) }
.kdbg .runtime { color:var(--blue) }
.kdbg .idx { color:var(--amber) }
.kdbg .ast { color:var(--green) }
.kdbg .prov { color:var(--purple) }
.kdbg .error { color:var(--red) }
.kdbg .row { display:flex; align-items:center; flex-wrap:wrap; gap:6px }
.kdbg .push { margin-left:auto }
.kdbg .root:empty { display:none }
.kdbg .title,.kdbg .tools,.kdbg .foot { background:var(--bar); padding:7px 9px; border-bottom:1px solid var(--edge) }
.kdbg .title { gap:5px 6px; background:#11161e; font-size:11px; letter-spacing:-.24px }
.kdbg .title .time { margin-left:auto }
.kdbg .title b { font-size:12px; color:white }
.kdbg .title svg { color:var(--blue); width:17px; height:17px; vertical-align:-4px }
.kdbg .badge { border:1px solid currentColor; border-radius:3px; padding:1px 5px; font-weight:600; white-space:nowrap }
.kdbg .root { background:#242e3e; border-radius:10px; padding:2px 7px; color:#c9d9f1 }
.kdbg .tools { gap:6px 9px }
.kdbg .tier { display:flex }
.kdbg .tier button { border-radius:0; color:#aeb9c9 }
.kdbg .tier button[aria-pressed=true] { background:#183354; border-color:#345e88; color:#91caff }
.kdbg .run { border-color:#296841; background:#163923; color:#71de8c; font-weight:600 }
.kdbg .run svg { fill:currentColor; stroke:none }
.kdbg .icon-btn { padding:4px 7px; display:inline-flex; align-items:center; gap:5px }
.kdbg .icon-btn svg { margin-right:0 }
.kdbg .icon-btn[aria-pressed=true] { background:#183354; border-color:#345e88; color:#91caff }
.kdbg .grid {
  --col:46%; --top-h:310px; --bot-h:285px;
  display:grid;
  grid-template-columns:minmax(220px, var(--col)) 5px minmax(220px, 1fr);
  grid-template-rows:var(--top-h) 5px var(--bot-h);
  background:var(--bg);
}
.kdbg.wide .grid { --top-h:370px; --bot-h:320px }
.kdbg .pane { display:flex; flex-direction:column; min-width:0; min-height:0; height:100%; background:var(--bg); overflow:hidden }
.kdbg .p-tl { grid-column:1; grid-row:1 }
.kdbg .p-tr { grid-column:3; grid-row:1 }
.kdbg .p-bl { grid-column:1; grid-row:3 }
.kdbg .p-br { grid-column:3; grid-row:3 }
.kdbg .split-v { grid-column:2; grid-row:1 / 4; cursor:col-resize; background:linear-gradient(90deg, transparent 2px, var(--edge) 2px, var(--edge) 3px, transparent 3px); touch-action:none; z-index:2 }
.kdbg .split-h { grid-column:1 / 4; grid-row:2; cursor:row-resize; background:linear-gradient(180deg, transparent 2px, var(--edge) 2px, var(--edge) 3px, transparent 3px); touch-action:none; z-index:2 }
.kdbg .split-v:hover,.kdbg .split-v.drag { background:linear-gradient(90deg, transparent 1px, var(--blue) 1px, var(--blue) 4px, transparent 4px) }
.kdbg .split-h:hover,.kdbg .split-h.drag { background:linear-gradient(180deg, transparent 1px, var(--blue) 1px, var(--blue) 4px, transparent 4px) }
.kdbg.resizing { user-select:none }
.kdbg .tabs { flex:none; display:flex; align-items:center; min-height:30px; background:var(--bar); border-bottom:1px solid var(--edge); padding-right:7px; overflow-x:auto; white-space:nowrap }
.kdbg .tabs button { padding:7px 10px; border:none; border-radius:0; background:none; color:#aeb9c9 }
.kdbg .tabs [aria-pressed=true] { color:white; background:var(--bg); box-shadow:inset 0 2px var(--blue) }
.kdbg .tabs .caption { padding:0 9px; color:var(--fg) }
.kdbg .scroll { min-height:0; flex:1; overflow:auto; overscroll-behavior:contain; position:relative }
.kdbg .editor { position:relative; display:flex; min-height:0; flex:1; font-size:12px }
.kdbg .gutter { padding:8px 8px 8px 2px; min-width:4.5ch; background:#11161e; color:#728197; text-align:right; white-space:pre; user-select:none; overflow:hidden; border-right:1px solid var(--line) }
.kdbg .edit { flex:1; position:relative; overflow:hidden }
.kdbg .edit textarea,.kdbg .ink { position:absolute; inset:0; width:100%; height:100%; overflow:auto; padding:8px; white-space:pre; tab-size:2; resize:none; overflow-wrap:normal }
.kdbg .ink { pointer-events:none; overflow:hidden; color:#d2deed }
.kdbg .edit textarea { color:transparent; caret-color:white; background:transparent }
.kdbg .edit textarea::selection { background:#438af755; color:transparent }
@media (forced-colors:active) { .kdbg .ink { display:none } .kdbg .edit textarea { color:CanvasText } }
.kdbg .listing { white-space:pre; padding:5px 0 }
.kdbg .listing > div { padding:1px 8px; width:max-content; min-width:100% }
.kdbg .listing > div:hover,.kdbg .symbol:hover { background:#161f2c }
.kdbg .label { background:#141e2b; color:#91caff; font-weight:600 }
.kdbg .listing .selected,.kdbg .selected { background:#183354; box-shadow:inset 2px 0 var(--blue) }
.kdbg .map { padding:9px; border-bottom:1px solid var(--line); font-size:11px }
.kdbg .section:hover,.kdbg .jumps button:hover { background:#202c3e }
.kdbg .bar { height:8px; display:flex; gap:2px; margin-bottom:7px }
.kdbg .bar button { background:currentColor; padding:0; border:0; border-radius:1px }
.kdbg .bar button:hover:enabled { background:currentColor; filter:brightness(1.3) }
.kdbg .legend { justify-content:space-between; gap:2px 5px; letter-spacing:-.25px }
.kdbg .legend span::before { content:""; display:inline-block; width:6px; height:6px; margin-right:4px; background:currentColor }
.kdbg .legend b { font-weight:400; color:#cdd7e4 }
.kdbg .symbol { padding:7px 9px; border-bottom:1px solid var(--line) }
.kdbg .symbol .name { background:none; padding:0; color:#a5d2ff; font-weight:600; border:none; white-space:normal; overflow-wrap:anywhere; text-align:left; font-size:12px }
.kdbg .symbol .detail { cursor:pointer }
.kdbg .mini button,.kdbg .symbol button:not(.name) { font-size:11px; padding:2px 5px }
.kdbg .detail { font-size:11px; gap:10px; margin-top:3px }
.kdbg .fold { border-radius:2px; background:#34291c; padding:0 3px }
.kdbg .fold.ast { background:#132e22 }
.kdbg .slice,.kdbg .diff { white-space:pre-wrap; overflow-wrap:anywhere; padding:6px 0 1px; font-size:11px }
.kdbg .sections { min-width:420px; font-size:11px }
.kdbg .section { width:100%; display:grid; grid-template-columns:3ch 1.2fr 9ch 9ch 6ch 11ch; text-align:left; padding:4px 7px; border:0; border-bottom:1px solid var(--line); background:none; border-radius:0 }
.kdbg .log { padding:8px 10px; line-height:1.48; white-space:pre-wrap; overflow-wrap:anywhere }
.kdbg .log .dump { font-size:11px; white-space:pre }
.kdbg .chips,.kdbg .jumps { gap:4px; padding:5px 7px; border-top:1px solid var(--line) }
.kdbg .chips button,.kdbg .jumps button { padding:2px 4px }
.kdbg .prompt { padding:6px 9px; border-top:1px solid var(--edge); background:#111824; color:#90c8ff }
.kdbg .prompt input { flex:1; min-width:0; color:white; padding:1px 4px }
.kdbg .jumps { border-top:0; border-bottom:1px solid var(--line) }
.kdbg .hex { font-size:11px; padding:5px 6px; white-space:pre; line-height:1.5; letter-spacing:-.25px }
.kdbg .hex :is(.byte,.col-byte) { display:inline-block; width:2.78ch; text-align:center }
.kdbg .hex :is(.byte,.col-byte):nth-child(9) { margin-right:.6ch }
.kdbg .hex .active { background:#275437; color:#d7ffe1 }
.kdbg .hex .cursor { box-shadow:inset 0 -2px var(--blue); background:#1c3652; color:white }
.kdbg .hex .ruler { min-width:100%; position:sticky; top:-5px; background:var(--bg); width:max-content; color:var(--dim); border-bottom:1px solid var(--line); padding-bottom:2px; margin-bottom:2px }
.kdbg .hex :is(.address,.column) { display:inline-block; width:9ch }
.kdbg .hex .ascii { margin-left:1ch; color:#a9b7cb }
.kdbg .patch { padding:8px; display:flex; flex-direction:column; gap:7px }
.kdbg .patch textarea { flex:1; min-height:74px; width:100%; border:1px solid var(--edge); padding:6px; resize:none; color:#d8e6fa; background:#0b0e13 }
.kdbg .patch select { max-width:100% }
.kdbg .struct { padding:8px 10px; font-size:11px; line-height:1.45 }
.kdbg .struct-head { display:flex; align-items:center; flex-wrap:wrap; gap:6px; padding-bottom:7px; margin-bottom:8px; border-bottom:1px solid var(--line) }
.kdbg .struct-kv { display:grid; grid-template-columns:minmax(115px, auto) 1fr; gap:3px 10px; margin-bottom:9px; padding:6px 8px; background:#121720; border:1px solid var(--line); border-radius:3px }
.kdbg .struct-kv b { color:var(--dim); font-weight:400 }
.kdbg .struct-kv span { overflow-wrap:anywhere }
.kdbg .struct-card { padding:6px 8px; margin-bottom:6px; background:#11161f; border:1px solid var(--line); border-radius:3px }
.kdbg .struct-json { margin:8px 0 0; padding:7px 8px; background:#0b0e13; border:1px solid var(--line); border-radius:3px; white-space:pre-wrap; overflow-wrap:anywhere; font-size:10.5px; line-height:1.4; color:#c8d6e8 }
.kdbg .jk { color:#79c0ff } .kdbg .js { color:#a5d6ff } .kdbg .jn { color:#e3a857 } .kdbg .jb { color:#bc8cff }
.kdbg .foot { border:0; border-top:1px solid var(--edge); font-size:11px; padding:5px 9px }
@container (max-width:775px) {
  .kdbg .grid { grid-template-columns:minmax(0,1fr); grid-template-rows:auto; gap:1px; background:var(--edge) }
  .kdbg .p-tl,.kdbg .p-tr,.kdbg .p-bl,.kdbg .p-br { grid-column:1; grid-row:auto; height:275px }
  .kdbg .split-v,.kdbg .split-h { display:none }
  .kdbg .title .push,.kdbg .tools .push,.kdbg .title .time { margin-left:0 }
  .kdbg .title { justify-content:flex-start }
}
@container (max-width:520px) {
  .kdbg .title,.kdbg .tools { gap:5px }
  .kdbg .tabs button { padding:7px 6px }
  .kdbg .tabs,.kdbg .tools { font-size:11px }
  .kdbg .compact { display:none }
  .kdbg .symbol { padding:6px }
  .kdbg .prompt,.kdbg .editor,.kdbg .patch textarea { font-size:12px }
  .kdbg .tools button { padding:5px }
  .kdbg .legend { display:grid; grid-template-columns:1fr 1fr }
  .kdbg .hex :is(.byte,.col-byte) { width:2.4ch }
  .kdbg .hex :is(.address,.column) { width:8.6ch }
  .kdbg .jumps button { padding:3px 2px }
  .kdbg .jumps { padding:5px 4px; gap:3px }
  .kdbg .foot .push { margin-left:0 }
  .kdbg .bottom { height:292px }
}
@container (max-width:315px) {
  .kdbg .tabs .ram { font-size:0 }
  .kdbg .tabs .ram::after { content:"0 B RAM"; font-size:11px }
  .kdbg .symbol .row { gap:3px; font-size:11px }
  .kdbg .symbol .name { font-size:11px }
  .kdbg .tools { display:grid; grid-template-columns:1fr 1fr; padding:6px; gap:4px }
  .kdbg .tools .tier { grid-column:1/-1; grid-row:2 }
  .kdbg .tools .tier button { flex:1 }
  .kdbg .tools .push { grid-column:2; grid-row:1 }
  .kdbg .tools select { min-width:0; padding:5px 2px; width:100% }
  .kdbg .tools button { padding:5px 1px; min-width:0; overflow:hidden; text-overflow:ellipsis }
  .kdbg .tools svg { display:none }
  .kdbg .jumps button { padding:4px 2px }
  .kdbg .jumps button:first-child { font-size:0 }
  .kdbg .jumps button:first-child::after { content:"@hdr"; font-size:11px }
}
</style>
<div class="title row">
  <b><svg viewBox="0 0 18 18" aria-hidden="true"><rect x="1" y="2" width="16" height="14" rx="2"/><path d="m4 6 3 3-3 3m5 0h5"/></svg>KaryonDbg</b>
  <span>— Self-Carrying Binary Inspector</span><span class="dim">[wasm32 • chromatin 2.1]</span>
  <span class="push badge" data-el="status" role="status">READY</span>
  <span class="root" data-el="root"></span><span class="dim time" data-el="time"></span>
</div>
<div class="tools row">
  <select data-el="preset" aria-label="Preset"></select>
  <div class="tier"><button data-tier="fast">T0:Contracts</button><button data-tier="release">T1:Elided</button></div>
  <button class="run" data-cmd="g"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3 1v14l12-7z"/></svg>F5 Build &amp; Run</button>
  <button data-cmd="!verify" data-binary><svg viewBox="0 0 16 16" aria-hidden="true"><path d="m8 1 6 2v5q0 4-6 7-6-3-6-7V3zM5 8l2 2 4-5"/></svg>Verify (!verify)</button>
  <button class="push icon-btn" data-el="expand" aria-pressed="false" title="Stretch to full window width" aria-label="Stretch to full window width"><svg data-el="expand-icon" viewBox="0 0 16 16" aria-hidden="true"><path d="M10 2h4v4m0-4-4.5 4.5M6 14H2v-4m0 4 4.5-4.5M2 6V2h4M2 2l4.5 4.5M14 10v4h-4m4 0-4.5-4.5"/></svg></button>
</div>
<div class="grid" data-el="grid">
  <div class="pane p-tl">
    <div class="tabs">
      <button data-tab="source">Source</button><button data-tab="disasm">Disasm (u)</button><button data-tab="pseudo">Pseudo (!view)</button>
      <span class="dim push compact" data-el="position"></span>
    </div>
    <div class="editor" data-panel="source">
      <div class="gutter" data-el="lines" aria-hidden="true"></div>
      <div class="edit">
        <div class="ink" data-el="ink" aria-hidden="true"></div>
        <textarea data-el="source" aria-label="Karyon source editor" wrap="off" spellcheck="false" autocapitalize="off" autocomplete="off"></textarea>
      </div>
    </div>
    <div class="scroll listing" data-panel="disasm"></div>
    <div class="scroll listing" data-panel="pseudo"></div>
  </div>
  <div class="split-v" data-el="split-v" role="separator" aria-orientation="vertical" title="Drag to resize columns (double-click to reset)"></div>
  <div class="pane p-tr">
    <div class="tabs">
      <button data-tab="symbols">!chromatin</button><button data-tab="sections">Sections (lm)</button>
      <span class="push ast ram" title="Wasm custom sections occupy no linear memory">0 B runtime RAM</span>
    </div>
    <div class="map" data-el="map"></div>
    <div class="scroll" data-panel="symbols"></div>
    <div class="scroll" data-panel="sections"></div>
  </div>
  <div class="split-h" data-el="split-h" role="separator" aria-orientation="horizontal" title="Drag to resize rows (double-click to reset)"></div>
  <div class="pane p-bl bottom">
    <div class="tabs"><span class="caption"><span class="runtime">&gt;_</span> Command</span><button class="push" data-cmd="help">? Help</button><button data-cmd="cls">Clear</button></div>
    <div class="scroll log" data-el="log" role="log" aria-label="Command output"></div>
    <div class="chips mini row">
      <button data-cmd="!chromatin">!chromatin</button><button data-cmd="lm">lm</button><button data-cmd="!verify">!verify</button><button data-cmd="u">u</button><button data-cmd="db 0">db 0</button><button data-el="quick">!unfold &lt;fn&gt;</button><button data-cmd="g">g</button>
    </div>
    <label class="prompt row">0:000&gt;<input data-el="command" aria-label="Debugger command" placeholder="Enter command or ? for help" spellcheck="false" autocomplete="off" autocapitalize="off"></label>
  </div>
  <div class="pane p-br bottom">
    <div class="tabs">
      <button data-tab="hex">Hex Dump (db)</button><button data-tab="struct">Structured</button><button data-tab="patch">Live Patcher (!patch)</button>
      <span class="dim push compact" data-el="offset"></span>
    </div>
    <div data-panel="hex" style="display:flex;flex-direction:column;min-height:0;flex:1">
      <div class="jumps row mini">
        <button data-jump="hdr" class="runtime">@0x0000 hdr</button><button data-jump="code" class="runtime">@code</button><button class="idx" data-jump="karyon.idx">@idx</button><button class="ast" data-jump="karyon.ast">@ast</button><button class="prov" data-jump="karyon.prov">@prov</button>
        <button class="push" data-el="prev" aria-label="Previous hex page">◀</button><button data-el="next" aria-label="Next hex page">▶</button>
      </div>
      <div data-el="hex" class="scroll hex" tabindex="0" aria-label="Wasm hex and ASCII"></div>
    </div>
    <div data-panel="struct" class="scroll struct" aria-label="Structured section viewer"></div>
    <div data-panel="patch" class="scroll patch">
      <div class="row"><select data-el="target" aria-label="Patch function"></select><button data-el="load" data-binary>Unfold Slice into Editor</button></div>
      <textarea data-el="replacement" aria-label="Patch source" spellcheck="false" placeholder="Select a function and explicitly unfold its slice." disabled></textarea>
      <div><button class="run" data-el="apply" disabled>Apply Offline Patch &amp; Rebuild</button></div>
      <div class="diff" data-el="diff" role="status"></div>
    </div>
  </div>
</div>
<div class="foot row dim">
  <span data-el="file" class="runtime"></span>
  <span class="push">Browser Wasm · synchronous · 32 MiB arena · free is a no-op</span>
</div>`;
function mountDebugger(root, api, compileSeqRef) {
    root.innerHTML = debuggerWindow;
    const el = (key) => root.querySelector(`[data-el="${key}"]`);
    const panel = (key) => root.querySelector(`[data-panel="${key}"]`);
    const preset = el('preset');
    const source = el('source');
    const prompt = el('command');
    const target = el('target');
    const replacement = el('replacement');
    const apply = el('apply');
    const log = el('log');
    const dump = el('hex');
    const history = [];
    const opened = new Map();
    let historyIndex = 0;
    let draft = '';
    let tier = 'fast';
    let result = null;
    let selected = '';
    let inspectedSection = 'karyon.idx';
    let range = null;
    let page = 0;
    const pageSize = 256;
    const hex = (n, digits = 8) => n.toString(16).padStart(digits, '0');
    const byte = (n) => hex(n, 2);
    const ascii = (n) => n >= 32 && n < 127 ? String.fromCharCode(n) : '.';
    const color = (s) => !s || s.runtimeLoaded ? 'runtime' : s.name.slice(7);
    const section = (name) => result.sections.find(s => s.name === name);
    // Escape user input before adding markup for lexical tokens. Identifiers in
    // the binary are restricted to ASCII letters, digits and underscores.
    const escape = (s) => s.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
    function highlightJson(obj) {
        const raw = escape(JSON.stringify(obj, null, 2));
        return raw.replace(/("(?:\\.|[^"\\])*")(\s*:)?|\b(true|false|null)\b|-?\d+(?:\.\d+)?/g, (m, str, colon, bool) => {
            if (str)
                return `<span class="${colon ? 'jk' : 'js'}">${str}</span>${colon ?? ''}`;
            if (bool)
                return `<span class="jb">${m}</span>`;
            return `<span class="jn">${m}</span>`;
        });
    }
    function highlight(text) {
        return text.replace(/[&<>]|\/\/.*|;[^\n]*|\b(?:mod|fn|pre|post|let|mut|set|if|else|while|for|in|step|do|ret|return|requires|ensures|i64|f64|bool|u8|buf_u8|buf_f64|void|true|false|io|alloc|write|print_i64|print_f64|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\b/g, token => {
            if (/^[&<>]/.test(token))
                return escape(token);
            const cls = /^[;/]/.test(token) ? 'dim' : /^\d/.test(token) ? 'idx'
                : /^(i64|f64|bool|u8|buf_|void|true|false)/.test(token) ? 'ast'
                    : /^(io|alloc|write|print_)/.test(token) ? 'runtime' : 'prov';
            return `<span class="${cls}">${escape(token)}</span>`;
        });
    }
    function write(message, cls = '') {
        const line = document.createElement('div');
        line.className = cls;
        line.textContent = message;
        log.append(line);
        while (log.childElementCount > 500)
            log.firstElementChild.remove();
        log.scrollTop = log.scrollHeight;
    }
    function status(message, cls) {
        el('status').className = 'push badge ' + cls;
        el('status').textContent = message;
    }
    function show(key) {
        const pane = panel(key).parentElement;
        pane.querySelectorAll('[data-panel]').forEach(p => { p.hidden = p.dataset.panel !== key; });
        pane.querySelectorAll('button[data-tab]').forEach(b => b.setAttribute('aria-pressed', String(b.getAttribute('data-tab') === key)));
        el('position').hidden = panel('source').hidden;
        el('offset').hidden = panel('hex').hidden;
        if (key === 'source')
            syncEditor();
    }
    function syncEditor() {
        el('lines').scrollTop = el('ink').scrollTop = source.scrollTop;
        el('ink').scrollLeft = source.scrollLeft;
        const before = source.value.slice(0, source.selectionStart);
        el('position').textContent = `Ln ${before.split('\n').length}, Col ${before.length - before.lastIndexOf('\n')}`;
    }
    function paintEditor() {
        el('lines').textContent = source.value.split('\n').map((_, i) => i + 1).join('\n');
        el('ink').innerHTML = highlight(source.value) + '\n';
        syncEditor();
    }
    function setSource(code) {
        source.value = code;
        source.setSelectionRange(0, 0);
        source.scrollTop = source.scrollLeft = 0;
        show('source');
        paintEditor();
    }
    function listing(key, fn = '') {
        show(key);
        const view = panel(key);
        if (!result)
            return;
        if (!view.childElementCount) {
            if (key === 'pseudo') {
                view.innerHTML = result.pseudo.split('\n').map(line => {
                    const name = /^fn (\w+)\(/.exec(line)?.[1];
                    return `<div${name ? ` data-fn="${name}" class="label"` : ''}>${highlight(line) || ' '}</div>`;
                }).join('');
            }
            else {
                const moduleName = result.idxObj.module;
                view.innerHTML = api.disassemble(result).map(({ name, rows }) => `<div data-fn="${name}" class="label">${escape(moduleName)}!${name}:</div>` +
                    rows.map(({ offset, bytes, text }) => {
                        const [op, ...args] = text.split(' ');
                        const cls = op === 'unreachable' ? 'error' : /^(call|br|br_if|return|loop|block|if|end|else)$/.test(op) ? 'prov' : 'runtime';
                        return `<div><span class="dim">${hex(offset)}</span>  ${Array.from(bytes, byte).join(' ').padEnd(12)} <span class="${cls}">${op}</span> <span class="idx">${escape(args.join(' '))}</span></div>`;
                    }).join('')).join('');
            }
        }
        for (const label of view.querySelectorAll('[data-fn]')) {
            label.classList.toggle('selected', label.dataset.fn === fn);
            if (label.dataset.fn === fn)
                view.scrollTo(0, label.offsetTop);
        }
    }
    function renderMap(r) {
        const runtimeSize = 8 + r.sections.reduce((n, s) => n + (s.runtimeLoaded ? s.totalBytes : 0), 0);
        const groups = [{ name: 'hdr', label: 'Runtime', size: runtimeSize },
            ...r.sections.filter(s => !s.runtimeLoaded).map(s => ({ name: s.name, label: s.name, size: s.totalBytes }))];
        el('map').innerHTML = '<div class="bar">' + groups.map(({ name, label, size }) => `<button class="${color(section(name))}" style="flex:${size}" data-inspect="${name}" title="${label} • ${size} B (click to inspect)" aria-label="Inspect ${label}"></button>`).join('') + '</div><div class="row legend">' + groups.map(({ name, label, size }) => `<span class="${color(section(name))}">${label} <b>${size} B</b></span>`).join('') + '</div>';
        panel('sections').innerHTML = `<div class="sections"><div class="section dim"><span>ID</span><span>Name</span><span>Start</span><span title="Exclusive end offset">End</span><span>Bytes</span><span>Loader</span></div>` +
            r.sections.map(s => `<button class="section${s.name === inspectedSection ? ' selected' : ''}" data-inspect="${s.name}"><span>${s.id}</span><span class="${color(s)}">${s.name}</span><span class="dim">${hex(s.offset)}</span><span class="dim">${hex(s.offset + s.totalBytes)}</span><span>${s.totalBytes}</span><span>${s.runtimeLoaded ? 'MAPPED' : 'NON-LOADED'}</span></button>`).join('') + '</div>';
    }
    function renderStructured(name = inspectedSection, reveal = false) {
        const view = panel('struct');
        if (!result) {
            view.textContent = 'Build a module first.';
            return;
        }
        inspectedSection = name || 'karyon.idx';
        if (reveal)
            show('struct');
        panel('sections').querySelectorAll('[data-inspect]').forEach(row => {
            row.classList.toggle('selected', row.dataset.inspect === inspectedSection);
        });
        const sec = section(inspectedSection);
        const cls = color(sec);
        const offset = sec ? sec.offset : 0;
        const pills = ['hdr', 'code', 'karyon.idx', 'karyon.ast', 'karyon.prov']
            .map(k => {
            const s = section(k);
            const active = k === inspectedSection ? ' style="border-color:var(--blue);background:#183354"' : '';
            return `<button data-inspect="${k}" class="${color(s)}"${active}>${k === 'hdr' ? 'hdr' : k}</button>`;
        }).join('');
        const header = `<div class="struct-head mini">
      <b class="${cls}" style="font-size:12px">${escape(inspectedSection === 'hdr' ? 'wasm header' : inspectedSection)}</b>
      <span class="dim">${sec ? `0x${hex(sec.offset, 4)} · ${sec.totalBytes} B (${sec.payloadBytes} B payload)` : '0x0000 · 8 B magic + version'}</span>
      <span class="fold ${!sec || sec.runtimeLoaded ? 'runtime' : 'ast'}">${!sec || sec.runtimeLoaded ? 'RUNTIME MAPPED' : 'NON-LOADED · 0 B RAM'}</span>
      <button class="push" data-jump="${escape(inspectedSection)}">Hex @0x${hex(offset, 4)}</button>
    </div><div class="row mini" style="gap:4px;margin-bottom:8px">${pills}</div>`;
        if (inspectedSection === 'karyon.idx') {
            const idx = result.idxObj;
            const kv = `<div class="struct-kv">
        <b>format</b><span>${escape(idx.format)}</span>
        <b>module</b><span>${escape(idx.module)}</span>
        <b>merkle_root</b><span class="idx">#${escape(idx.merkle_root)}</span>
        <b>functions</b><span>${idx.functions.length} (${idx.order.map(escape).join(', ')})</span>
      </div>`;
            const cards = idx.functions.map(f => {
                const isOpen = opened.has(f.name);
                const sig = `(${f.params.map(([p, t]) => `${p}: ${t}`).join(', ')}) → ${f.ret}`;
                const contracts = [...f.pre.map(c => `pre ${c}`), ...f.post.map(c => `post ${c}`)].join('  ·  ');
                return `<div class="struct-card">
          <div class="row"><b class="runtime">${escape(f.name)}</b><span class="dim">${escape(sig)}</span><span class="ast">(${escape(f.effects.join(' '))})</span>
            <span class="push row mini"><span class="fold ${isOpen ? 'ast' : 'idx'}">[${isOpen ? 'UNFOLDED' : 'FOLDED'}]</span><button data-cmd="!unfold ${escape(f.name)}">Unfold</button></span></div>
          <div class="dim" style="margin-top:3px">#${f.hash.slice(0, 16)}…  ·  slice +${f.ast_offset}[${f.ast_len} B]${contracts ? '  ·  ' + escape(contracts) : ''}</div>
        </div>`;
            }).join('');
            view.innerHTML = header + kv + cards + `<pre class="struct-json">${highlightJson(idx)}</pre>`;
        }
        else if (inspectedSection === 'karyon.ast') {
            const prov = result.provObj;
            const astSec = section('karyon.ast');
            const payloadBase = astSec.offset + astSec.totalBytes - astSec.data.length;
            const ratio = prov.ast_compressed_bytes ? (prov.ast_raw_bytes / prov.ast_compressed_bytes).toFixed(2) + '×' : '—';
            const kv = `<div class="struct-kv">
        <b>compression</b><span>${escape(prov.ast_compression)} (per-function independent slices)</span>
        <b>raw / packed</b><span>${prov.ast_raw_bytes} B → ${prov.ast_compressed_bytes} B (${ratio})</span>
        <b>unfolded</b><span>${opened.size} / ${result.idxObj.functions.length} functions unpacked (explicit lazy unfold only)</span>
      </div>`;
            const cards = result.idxObj.functions.map(f => {
                const src = opened.get(f.name);
                const abs = payloadBase + f.ast_offset;
                return `<div class="struct-card">
          <div class="row"><b class="ast">${escape(f.name)}</b><span class="dim">@0x${hex(abs, 4)} · +${f.ast_offset}[${f.ast_len} B]</span>
            <span class="push row mini"><span class="fold ${src ? 'ast' : 'idx'}">[${src ? 'UNFOLDED' : 'FOLDED'}]</span><button data-cmd="!unfold ${escape(f.name)}">${src ? 'Highlight Hex' : 'Unfold Slice'}</button></span></div>
          ${src ? `<div class="slice">${highlight(src)}</div>` : `<div class="dim" style="margin-top:3px">Compressed bytes stay folded on disk until explicitly unfolded.</div>`}
        </div>`;
            }).join('');
            view.innerHTML = header + kv + cards;
        }
        else if (inspectedSection === 'karyon.prov') {
            const prov = result.provObj;
            const kv = `<div class="struct-kv">
        <b>format</b><span>${escape(prov.format)}</span>
        <b>module / tier</b><span>${escape(prov.module)} · ${escape(prov.tier)}</span>
        <b>merkle_root</b><span class="prov">#${escape(prov.merkle_root)}</span>
        <b>clean_wasm_sha256</b><span class="runtime">${escape(prov.clean_wasm_sha256)}</span>
        <b>ast_bytes</b><span>${prov.ast_raw_bytes} B raw / ${prov.ast_compressed_bytes} B (${escape(prov.ast_compression)})</span>
        <b>snapshot_uri</b><span>${escape(prov.snapshot_uri)}</span>
      </div>`;
            view.innerHTML = header + kv + `<pre class="struct-json">${highlightJson(prov)}</pre>`;
        }
        else if (inspectedSection === 'code' && sec) {
            const dis = api.disassemble(result);
            const kv = `<div class="struct-kv">
        <b>section_id</b><span>${sec.id} (Wasm code)</span>
        <b>functions</b><span>${dis.length} compiled function bodies</span>
        <b>size</b><span>${sec.totalBytes} B total (${sec.payloadBytes} B payload)</span>
      </div>`;
            const cards = dis.map(({ name, rows }) => {
                const start = rows[0]?.offset ?? sec.offset;
                return `<div class="struct-card"><div class="row"><b class="runtime">${escape(result.idxObj.module)}!${escape(name)}</b><span class="dim">@0x${hex(start, 4)} · ${rows.length} ops</span><button class="push mini" data-cmd="u ${escape(name)}">Disassemble</button></div></div>`;
            }).join('');
            view.innerHTML = header + kv + cards;
        }
        else {
            const detail = inspectedSection === 'hdr'
                ? `<div class="struct-kv"><b>magic</b><span class="runtime">00 61 73 6d ("\\0asm")</span><b>version</b><span>01 00 00 00 (Wasm 1.0)</span><b>total_file</b><span>${result.packedWasm.length} B (${result.sections.length} sections)</span></div>`
                : sec
                    ? `<div class="struct-kv"><b>section_id</b><span>${sec.id}</span><b>name</b><span>${escape(sec.name)}</span><b>file_range</b><span>0x${hex(sec.offset, 4)} .. 0x${hex(sec.offset + sec.totalBytes, 4)}</span><b>bytes</b><span>${sec.totalBytes} B total (${sec.payloadBytes} B payload)</span><b>loader</b><span>${sec.runtimeLoaded ? 'Mapped by Wasm runtime' : 'Ignored by Wasm runtime'}</span></div><pre class="struct-json">${escape(Array.from(sec.data.slice(0, 192), b => b >= 32 && b < 127 ? String.fromCharCode(b) : '.').join(''))}</pre>`
                    : '<div class="dim">Section not present in this build.</div>';
            view.innerHTML = header + detail;
        }
    }
    function renderSymbols() {
        if (!result)
            return;
        panel('symbols').innerHTML = result.idxObj.functions.map(f => {
            const src = opened.get(f.name);
            return `<div class="symbol${f.name === selected ? ' selected' : ''}">
        <div class="row"><button class="name" data-cmd="u ${f.name}" title="Disassemble ${f.name}">${f.name}</button><span class="dim">(${f.effects.join(' ')})</span>
        <span class="row push"><button data-cmd="!unfold ${f.name}">Unfold</button><button data-cmd="!patch ${f.name}">Patch</button></span></div>
        <div class="row detail" data-symbol="${f.name}"><span class="fold ${src ? 'ast' : 'idx'}">[${src ? 'UNFOLDED' : 'FOLDED'}]</span>
        <span title="${f.hash}">#${f.hash.slice(0, 8)}</span><span class="dim">+${f.ast_offset}[${f.ast_len} B]</span></div>
        ${src ? `<div class="slice">${highlight(src)}</div>` : ''}
      </div>`;
        }).join('');
    }
    function jump(offset, reveal = true) {
        if (!result)
            return;
        if (reveal)
            show('hex');
        const { packedWasm, sections } = result;
        page = offset;
        const end = Math.min(offset + pageSize, packedWasm.length);
        el('offset').textContent = '0x' + hex(offset, 4);
        el('prev').disabled = offset === 0;
        el('next').disabled = end === packedWasm.length;
        const columns = Array.from({ length: 16 }, (_, i) => `<span class="col-byte">${byte(i)}</span>`).join('');
        const lines = [`<div class="ruler" aria-hidden="true"><span class="column">Offset</span>${columns}<span class="ascii">ASCII</span></div>`];
        for (let pos = page; pos < end; pos += 16) {
            let bytes = '', chars = '';
            for (let i = pos; i < pos + 16; i++) {
                if (i >= end) {
                    bytes += '<span class="byte">  </span>';
                    continue;
                }
                const s = sections.find(s => i >= s.offset && i < s.offset + s.totalBytes);
                const state = range && i >= range.start && i < range.end ? 'active' : i === offset ? 'cursor' : '';
                bytes += `<span class="byte ${color(s)} ${state}" title="${s?.name ?? 'header'} @ 0x${hex(i)}">${byte(packedWasm[i])}</span>`;
                chars += `<span class="${state}">${escape(ascii(packedWasm[i]))}</span>`;
            }
            lines.push(`<div><span class="dim address">${hex(pos)}</span>${bytes}<span class="ascii">${chars}</span></div>`);
        }
        dump.innerHTML = lines.join('');
        dump.scrollTo(0, 0);
    }
    function resetPatch(name) {
        target.value = name;
        replacement.value = opened.get(name) ?? '';
        replacement.disabled = !replacement.value;
        apply.disabled = replacement.disabled;
        el('diff').textContent = '';
    }
    function clearBinary() {
        result = null;
        opened.clear();
        selected = '';
        range = null;
        for (const key of ['disasm', 'pseudo', 'symbols', 'sections', 'struct'])
            panel(key).textContent = 'Build a module first.';
        for (const key of ['time', 'root', 'file', 'hex', 'offset', 'map', 'target'])
            el(key).replaceChildren();
        el('root').title = '';
        resetPatch('');
        root.querySelectorAll('[data-binary],[data-jump],[data-inspect],[data-tab]:not([data-tab="source"]),[data-el="prev"],[data-el="next"],[data-el="quick"]').forEach(b => { b.disabled = true; });
        show('source');
        show('symbols');
        show('hex');
    }
    function display(r) {
        result = r;
        opened.clear();
        selected = '';
        range = null;
        root.querySelectorAll('button').forEach(b => { b.disabled = false; });
        const { checkMs, buildMs, runMs } = r.timings;
        el('root').textContent = '#' + r.idxObj.merkle_root.slice(0, 8);
        el('root').title = r.idxObj.merkle_root;
        el('time').textContent = `chk ${checkMs} · bld ${buildMs} · run ${runMs} ms`;
        el('file').textContent = `${r.idxObj.module}.wasm · ${r.packedWasm.length} B · ${r.idxObj.format}`;
        target.replaceChildren(...r.idxObj.functions.map(f => new Option(f.name, f.name)));
        resetPatch(target.value);
        for (const key of ['disasm', 'pseudo']) {
            panel(key).replaceChildren();
            if (!panel(key).hidden)
                listing(key);
        }
        renderMap(r);
        renderSymbols();
        renderStructured(inspectedSection, false);
        jump(0, false);
        write(`Loaded ${r.idxObj.module}.wasm  ${r.packedWasm.length} B  #${r.idxObj.merkle_root.slice(0, 8)}`, 'runtime');
        write(`${r.idxObj.functions.length} folded symbols · ${r.provObj.ast_compression} · 0 B runtime RAM for custom sections`, 'dim');
        if (r.stdout.length)
            write('stdout  ' + r.stdout.join('\nstdout  '));
        if (r.trapError)
            write(`${r.trapError.fn}! ${r.trapError.contract_violation}`, 'error');
        if (r.runtimeError)
            write(r.runtimeError, 'error');
        const failed = r.trapError || r.runtimeError;
        const low = BigInt.asUintN(8, BigInt(r.exitCode)).toString();
        write('EXIT ' + r.exitCode + (low === r.exitCode ? '' : `  (POSIX 8-bit: ${low})`), failed ? 'error' : 'ast');
        status(r.trapError ? 'BREAK: TRAP 101' : r.runtimeError ? 'BREAK: RUNTIME' : 'READY', failed ? 'error' : 'ast');
    }
    function report(error) {
        const details = error?.diagnostics;
        const errors = details?.length ? details : [{ code: 'E_DEBUG', message: String(error) }];
        for (const d of errors) {
            write([d.code, d.fn, d.message, d.node, d.expected && `expected ${d.expected}, got ${d.actual}`].filter(Boolean).join('  '), 'error');
        }
        return errors[0];
    }
    let building = false;
    function lockPatch(lock) {
        building = lock;
        target.disabled = lock || !result;
        replacement.disabled = lock || !opened.has(target.value);
        apply.disabled = replacement.disabled || !replacement.value.trim();
        el('load').disabled = lock || !result;
    }
    async function build(patch = false) {
        const seq = ++compileSeqRef.current;
        const prior = patch ? result : null;
        const name = target.value;
        const edit = replacement.value;
        status('RUNNING', 'idx');
        lockPatch(true);
        el('diff').textContent = '';
        write(`${prior ? 'Rebuilding ' + name : 'Compiling'} · ${tier === 'fast' ? 'T0 contracts' : 'T1 elided'}`, 'dim');
        try {
            const next = prior
                ? await api.patchBinary(prior.packedWasm, name, edit, tier)
                : await api.buildAndRun(source.value, tier);
            if (seq !== compileSeqRef.current)
                return;
            if (prior) {
                // Add whitespace only. Embedded source is canonical and has no newlines.
                setSource(next.canonSrc.replace(/ \(fn /g, '\n  (fn ').replace(/ \((pre|post|let|mut|while|for|print_i64|print_f64) /g, '\n    ($1 '));
            }
            display(next);
            if (prior) {
                const summary = (r) => `#${r.idxObj.merkle_root.slice(0, 12)}  stdout ${r.stdout.join(' / ') || '(empty)'}  EXIT ${r.exitCode}`;
                const diff = `− ${summary(prior)}\n+ ${summary(next)}`;
                resetPatch(next.idxObj.order[prior.idxObj.order.indexOf(name)] ?? target.value);
                el('diff').textContent = diff;
                write(diff, 'ast');
            }
        }
        catch (error) {
            if (seq !== compileSeqRef.current)
                return;
            const diagnostic = report(error);
            status(diagnostic.code, 'error');
            if (prior)
                el('diff').textContent = `${diagnostic.code} • ${diagnostic.message}`;
            else
                clearBinary();
        }
        finally {
            if (seq === compileSeqRef.current)
                lockPatch(false);
        }
    }
    function choosePatch(name) {
        // Selection is index-only. Reuse explicitly opened text, never fetch here.
        compileSeqRef.current++;
        if (target.value !== name)
            resetPatch(name);
        show('patch');
    }
    async function unfold(name, loadEditor = false) {
        if (!result || building)
            return;
        const seq = ++compileSeqRef.current;
        try {
            const { entry, src, bytesRead, totalAstBytes } = await api.unfoldSingleFn(result.packedWasm, name);
            if (seq !== compileSeqRef.current)
                return;
            const ast = section('karyon.ast');
            const start = ast.offset + ast.totalBytes - ast.data.length + entry.ast_offset;
            range = { start, end: start + bytesRead };
            selected = entry.name;
            opened.set(selected, src);
            renderSymbols();
            renderStructured(inspectedSection, false);
            if (loadEditor || target.value !== selected || replacement.disabled)
                resetPatch(selected);
            const stayStruct = !loadEditor && !panel('struct').hidden;
            if (!loadEditor && !stayStruct)
                show('symbols');
            jump(start, !loadEditor && !stayStruct);
            write(`os.pread(fd, ${bytesRead}, 0x${hex(start)})  ${selected}\nkaryon.ast +${entry.ast_offset}[${bytesRead} B] / ${totalAstBytes} B`, 'ast');
            if (!loadEditor)
                write(src);
        }
        catch (error) {
            if (seq === compileSeqRef.current)
                report(error);
        }
    }
    function dumpBytes(r, address = '0', length = '64') {
        const offset = Number.parseInt(address, 16);
        const count = Number(length);
        if (!/^(?:0x)?[0-9a-f]+$/i.test(address) || offset >= r.packedWasm.length ||
            !Number.isSafeInteger(count) || count <= 0) {
            write('db [hex offset] [positive byte count] • offset must be inside the file', 'error');
            return;
        }
        jump(offset);
        const end = Math.min(r.packedWasm.length, offset + count);
        const lines = [];
        for (let pos = offset; pos < end; pos += 16) {
            const row = r.packedWasm.subarray(pos, Math.min(end, pos + 16));
            lines.push(`${hex(pos)}  ${Array.from(row, byte).join(' ').padEnd(47)}  |${Array.from(row, ascii).join('')}|`);
        }
        write(lines.join('\n'), 'dump');
    }
    async function verify(r) {
        const seq = compileSeqRef.current;
        try {
            const checks = await api.verifyBinary(r.packedWasm);
            if (seq !== compileSeqRef.current)
                return;
            const labels = { custom: 'Unique NON-LOADED custom sections', merkle: 'Index Merkle root vs provenance', sha256: 'Clean Wasm SHA-256', partition: 'Contiguous AST slice partition' };
            for (const key of Object.keys(labels)) {
                write(`${checks[key] ? 'PASS' : 'FAIL'}  ${labels[key]}`, checks[key] ? 'ast' : 'error');
            }
        }
        catch (error) {
            if (seq === compileSeqRef.current)
                report(error);
        }
    }
    function command(input) {
        const line = input.trim();
        if (!line)
            return;
        history.push(line);
        historyIndex = history.length;
        draft = '';
        write('0:000> ' + line, 'runtime');
        const [op, arg, length] = line.split(/\s+/);
        if (op === 'cls')
            return log.replaceChildren();
        if (op === 'g')
            return void build();
        if (op === '?' || op === 'help')
            return write('g / F5             Build & run\nlm                 Section map\n!chromatin / x     Interface index\n!unfold fn|#hash   Read one AST slice\n!view [fn]         Pseudocode\n!verify            Check binary and index\nu [fn]             Disassemble Wasm\ndb [hex] [len]     Dump bytes (decimal length)\n!patch fn          Open patcher\ncls                Clear log\n? / help           Commands');
        if (building)
            return write('Build in progress.', 'idx');
        if (!result)
            return write('Build a module first (g).', 'idx');
        const r = result;
        const functions = r.idxObj.functions;
        switch (op) {
            case 'lm':
                show('sections');
                for (const s of r.sections)
                    write(`${hex(s.offset)}–${hex(s.offset + s.totalBytes)} ${s.name.padEnd(12)} ${s.runtimeLoaded ? 'MAPPED' : 'NON-LOADED'} ${s.totalBytes} B`, color(s));
                break;
            case 'x':
            case '!chromatin':
                show('symbols');
                for (const f of functions)
                    write(`#${f.hash.slice(0, 8)} ${f.name}(${f.params.map(([p, t]) => p + ': ' + t).join(', ')}) → ${f.ret} (${f.effects.join(' ')}) +${f.ast_offset}[${f.ast_len} B]`, 'idx');
                break;
            case 'db':
                dumpBytes(r, arg, length);
                break;
            case '!verify':
                void verify(r);
                break;
            case '!unfold':
                if (arg)
                    void unfold(arg);
                else
                    write('Usage: !unfold <fn or #hash>', 'idx');
                break;
            case 'u':
            case '!view':
            case '!patch': {
                if ((arg || op === '!patch') && !functions.some(f => f.name === arg)) {
                    write(arg ? 'Unknown function: ' + arg : 'Usage: !patch <fn>', 'error');
                    break;
                }
                selected = arg ?? '';
                renderSymbols();
                if (op === '!patch')
                    choosePatch(arg);
                else
                    listing(op === 'u' ? 'disasm' : 'pseudo', arg);
                break;
            }
            default: write('Unknown command. Type ? for help.', 'error');
        }
    }
    function loadPreset() {
        const example = api.EXAMPLES[preset.value];
        preset.title = example.desc;
        setSource(example.code);
        show('symbols');
        show('hex');
        write(example.desc, 'dim');
        void build();
    }
    function setTier(value) {
        tier = value;
        root.querySelectorAll('[data-tier]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.tier === tier)));
    }
    // Bind to the window's own nodes so multiple article embeds stay independent.
    const frame = el('grid');
    function onClick(event) {
        const element = event.target;
        const symbol = element.closest('[data-symbol]')?.dataset.symbol;
        if (symbol)
            command('u ' + symbol);
        const button = element.closest('button');
        if (!button)
            return;
        const { cmd, tab, jump: name, inspect, tier: value } = button.dataset;
        if (cmd)
            command(cmd);
        if (tab === 'disasm' || tab === 'pseudo')
            listing(tab, selected);
        else if (tab === 'struct')
            renderStructured(inspectedSection, true);
        else if (tab)
            show(tab);
        if (inspect && result) {
            jump(section(inspect)?.offset ?? 0, false);
            renderStructured(inspect, true);
        }
        if (name && result)
            jump(section(name)?.offset ?? 0, true);
        if (value) {
            setTier(value);
            void build();
        }
    }
    frame.onclick = onClick;
    root.querySelector('.tools').onclick = onClick;
    // Optional stretch-to-window-width toggle icon.
    const expandBtn = el('expand');
    const expandIcon = el('expand-icon');
    const EXPAND_PATH = '<path d="M10 2h4v4m0-4-4.5 4.5M6 14H2v-4m0 4 4.5-4.5M2 6V2h4M2 2l4.5 4.5M14 10v4h-4m4 0-4.5-4.5"/>';
    const SHRINK_PATH = '<path d="M14 6h-4V2m0 4 4.5-4.5M2 10h4v4m0-4-4.5 4.5M6 2v4H2m4 0L1.5 1.5M10 14v-4h4m-4 0 4.5 4.5"/>';
    expandBtn.onclick = () => {
        const wide = root.classList.toggle('wide');
        expandBtn.setAttribute('aria-pressed', String(wide));
        const label = wide ? 'Shrink to article width' : 'Stretch to full window width';
        expandBtn.title = label;
        expandBtn.setAttribute('aria-label', label);
        expandIcon.innerHTML = wide ? SHRINK_PATH : EXPAND_PATH;
    };
    // Draggable vertical & horizontal pane splitters.
    const splitV = el('split-v');
    const splitH = el('split-h');
    splitV.onpointerdown = event => {
        event.preventDefault();
        splitV.setPointerCapture(event.pointerId);
        splitV.classList.add('drag');
        root.classList.add('resizing');
        const rect = frame.getBoundingClientRect();
        const move = (e) => {
            const pct = Math.min(78, Math.max(22, ((e.clientX - rect.left) / rect.width) * 100));
            frame.style.setProperty('--col', pct.toFixed(2) + '%');
        };
        const up = () => {
            splitV.classList.remove('drag');
            root.classList.remove('resizing');
            splitV.onpointermove = null;
            splitV.onpointerup = splitV.onpointercancel = null;
        };
        splitV.onpointermove = move;
        splitV.onpointerup = splitV.onpointercancel = up;
    };
    splitV.ondblclick = () => frame.style.removeProperty('--col');
    splitH.onpointerdown = event => {
        event.preventDefault();
        splitH.setPointerCapture(event.pointerId);
        splitH.classList.add('drag');
        root.classList.add('resizing');
        const topEl = frame.querySelector('.p-tl');
        const botEl = frame.querySelector('.p-bl');
        const startY = event.clientY;
        const startTop = topEl.getBoundingClientRect().height;
        const startBot = botEl.getBoundingClientRect().height;
        const total = startTop + startBot;
        const move = (e) => {
            const dy = e.clientY - startY;
            const nextTop = Math.min(total - 160, Math.max(160, startTop + dy));
            frame.style.setProperty('--top-h', Math.round(nextTop) + 'px');
            frame.style.setProperty('--bot-h', Math.round(total - nextTop) + 'px');
        };
        const up = () => {
            splitH.classList.remove('drag');
            root.classList.remove('resizing');
            splitH.onpointermove = null;
            splitH.onpointerup = splitH.onpointercancel = null;
        };
        splitH.onpointermove = move;
        splitH.onpointerup = splitH.onpointercancel = up;
    };
    splitH.ondblclick = () => {
        frame.style.removeProperty('--top-h');
        frame.style.removeProperty('--bot-h');
    };
    source.onscroll = source.onkeyup = source.onclick = source.onselect = syncEditor;
    source.oninput = () => {
        compileSeqRef.current++;
        if (result || building)
            clearBinary();
        lockPatch(false);
        status('EDITED', 'idx');
        paintEditor();
    };
    preset.onchange = loadPreset;
    target.onchange = () => {
        compileSeqRef.current++;
        resetPatch(target.value);
    };
    replacement.oninput = () => {
        compileSeqRef.current++;
        apply.disabled = !replacement.value.trim();
    };
    el('load').onclick = () => void unfold(target.value, true);
    apply.onclick = () => void build(true);
    el('quick').onclick = () => command('!unfold ' + (selected || target.value));
    el('prev').onclick = () => jump(Math.max(0, page - pageSize));
    el('next').onclick = () => jump(page + pageSize);
    prompt.onkeydown = event => {
        if (event.key === 'Enter' && !event.metaKey && !event.ctrlKey) {
            command(prompt.value);
            prompt.value = '';
        }
        else if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
            event.preventDefault();
            if (historyIndex === history.length)
                draft = prompt.value;
            historyIndex = Math.min(history.length, Math.max(0, historyIndex + (event.key === 'ArrowUp' ? -1 : 1)));
            prompt.value = history[historyIndex] ?? draft;
            prompt.setSelectionRange(prompt.value.length, prompt.value.length);
        }
    };
    function shortcut(event) {
        if (event.key === 'F5' || (event.key === 'Enter' && (event.ctrlKey || event.metaKey))) {
            event.preventDefault();
            command('g');
        }
    }
    frame.onkeydown = shortcut;
    root.querySelector('.tools').onkeydown = shortcut;
    for (const key of Object.keys(api.EXAMPLES))
        preset.add(new Option(key, key));
    preset.value = 'sieve';
    setTier('fast');
    clearBinary();
    loadPreset();
}
mountDebugger(document.getElementById('karyon-playground'), window.KaryonPlayground, { current: 0 });
})();
</script>"""

    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
  :root {{
    --bg: #faf9f6;
    --surface: #ffffff;
    --ink: #1a1d21;
    --muted: #5a6370;
    --accent: #1d4ed8;
    --accent-soft: #eff6ff;
    --border: #e5e7eb;
    --code-bg: #141820;
    --code-ink: #e6edf3;
    --inline-code-bg: #eef1f6;
  }}
  @media (prefers-color-scheme: dark) {{
    :root {{
      --bg: #0f1218;
      --surface: #161b22;
      --ink: #e6edf3;
      --muted: #8b949e;
      --accent: #60a5fa;
      --accent-soft: #172554;
      --border: #2a313c;
      --code-bg: #0b0e14;
      --code-ink: #e6edf3;
      --inline-code-bg: #1f2633;
    }}
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    background: var(--bg);
    color: var(--ink);
    font-family: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", Roboto, sans-serif;
    font-size: 18px;
    line-height: 1.72;
    -webkit-font-smoothing: antialiased;
  }}
  .page {{
    max-width: 780px;
    margin: 0 auto;
    padding: 56px 24px 96px;
  }}
  header {{
    margin-bottom: 36px;
    padding-bottom: 24px;
    border-bottom: 1px solid var(--border);
  }}
  .eyebrow {{
    font-size: 13px;
    font-weight: 600;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--accent);
    margin-bottom: 12px;
  }}
  h1 {{
    font-size: clamp(2rem, 4vw, 2.65rem);
    line-height: 1.15;
    letter-spacing: -0.025em;
    margin: 0 0 16px;
    font-weight: 800;
  }}
  .subtitle {{
    font-size: 1.15rem;
    line-height: 1.5;
    color: var(--muted);
    margin: 0 0 18px;
  }}
  .meta {{
    font-size: 14px;
    color: var(--muted);
    display: flex;
    gap: 16px;
    flex-wrap: wrap;
  }}
  h2 {{
    font-size: 1.55rem;
    line-height: 1.25;
    letter-spacing: -0.015em;
    margin: 48px 0 16px;
    padding-top: 12px;
    border-top: 1px solid var(--border);
  }}
  h3 {{
    font-size: 1.18rem;
    line-height: 1.35;
    margin: 30px 0 10px;
    color: var(--ink);
  }}
  p {{ margin: 0 0 20px; }}
  ul, ol {{ margin: 0 0 22px; padding-left: 24px; }}
  li {{ margin-bottom: 10px; }}
  a {{ color: var(--accent); text-decoration: none; border-bottom: 1px solid color-mix(in srgb, var(--accent) 40%, transparent); }}
  a:hover {{ border-bottom-color: var(--accent); }}
  code {{
    font-family: "JetBrains Mono", "Fira Code", ui-monospace, SFMono-Regular, Menlo, monospace;
    font-variant-ligatures: none;
    font-size: 0.86em;
    background: var(--inline-code-bg);
    padding: 2px 6px;
    border-radius: 5px;
  }}
  details {{
    margin: 22px 0;
    padding: 14px 18px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
  }}
  details[open] {{ padding-bottom: 16px; }}
  summary {{
    cursor: pointer;
    font-weight: 650;
    font-size: 0.96rem;
    color: var(--accent);
    list-style: none;
  }}
  summary::-webkit-details-marker {{ display: none; }}
  summary::before {{
    content: "▸ ";
    display: inline-block;
    margin-right: 6px;
    transition: transform 0.15s;
  }}
  details[open] > summary::before {{ content: "▾ "; }}
  details > p:first-of-type {{ margin-top: 12px; }}
  details > p:last-child {{ margin-bottom: 0; }}
  .code-block {{
    position: relative;
    margin: 24px 0;
    border-radius: 10px;
    overflow: hidden;
    border: 1px solid var(--border);
    background: var(--code-bg);
  }}
  .code-lang {{
    position: absolute;
    top: 8px;
    right: 12px;
    font-size: 11px;
    font-family: ui-monospace, monospace;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: #8b949e;
  }}
  .code-block pre {{
    margin: 0;
    padding: 20px 22px;
    overflow-x: auto;
    line-height: 1.5;
  }}
  .code-block code {{
    background: transparent;
    color: var(--code-ink);
    padding: 0;
    font-size: 14px;
  }}
  .table-wrap {{
    overflow-x: auto;
    margin: 26px 0;
    border: 1px solid var(--border);
    border-radius: 10px;
    background: var(--surface);
  }}
  table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 14px;
    line-height: 1.45;
  }}
  th, td {{
    padding: 10px 12px;
    border-bottom: 1px solid var(--border);
    white-space: nowrap;
  }}
  th {{
    font-weight: 650;
    background: color-mix(in srgb, var(--surface) 92%, var(--accent));
  }}
  tr:last-child td {{ border-bottom: none; }}
  blockquote {{
    margin: 24px 0;
    padding: 14px 20px;
    border-left: 3px solid var(--accent);
    background: var(--accent-soft);
    border-radius: 0 8px 8px 0;
  }}
  blockquote p {{ margin: 0; }}
  footer {{
    margin-top: 64px;
    padding-top: 24px;
    border-top: 1px solid var(--border);
    font-size: 14px;
    color: var(--muted);
  }}
  .page .kdbg {{
    width: min(1040px, 100vw - 48px);
    margin-inline: calc(50% - min(520px, 50vw - 24px));
  }}
</style>
</head>
<body>
<article class="page">
  <header>
    <div class="eyebrow">Origin Technology &middot; Research</div>
    <h1>{html.escape(title)}</h1>
    <p class="subtitle">{html.escape(subtitle)}</p>
    <div class="meta">
      <span>By {html.escape(author)}</span>
      <span>&middot;</span>
      <span>{html.escape(date)}</span>
      <span>&middot;</span>
      <span><a href="https://github.com/originsec/karyon" target="_blank" rel="noopener">github.com/originsec/karyon</a></span>
    </div>
  </header>

  {article_html}

  <footer>
    David Kaplan &middot; Origin Technology &middot; Prose lightly polished with local EcoHuman-1 (llama.cpp) and audited line-by-line against primary benchmark data. Code and arXiv preprint available at <a href="https://github.com/originsec/karyon" target="_blank" rel="noopener">github.com/originsec/karyon</a>.
  </footer>
</article>
{pg_boot}
</body>
</html>
"""
    OUT_HTML.write_text(page, encoding="utf-8")
    print(f"Wrote {OUT_HTML} ({len(page.encode('utf-8')):,} bytes)")


if __name__ == "__main__":
    main()
