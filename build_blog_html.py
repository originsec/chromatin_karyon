#!/usr/bin/env python3
"""Render blog_humanized.md into a crisp, self-contained technical editorial HTML page
with expandable <details> explainers and the real browser Karyon -> WebAssembly playground."""

import html
import re
from pathlib import Path

D = Path(__file__).resolve().parent
IN_MD = D / "blog_humanized.md"
OUT_HTML = D / "blog.html"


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
            out.append(f'<div class="code-block">{badge}<pre><code>{html.escape(code)}</code></pre></div>')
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

    playground_widget = """
<section class="playground" id="karyon-playground">
  <div class="pg-head">
    <div class="pg-title">Try Karyon Live in Your Browser (Karyon &rarr; Self-Carrying .wasm Compiler)</div>
    <div class="pg-sub">Separate client-side JS &rarr; WebAssembly compiler mirroring Karyon semantics + custom <code>karyon.*</code> sections with lazy per-function unfolding. Browser sandbox uses a 32 MiB bump arena (<code>free</code> is a no-op) and runs synchronously on the page thread.</div>
  </div>
  <div class="pg-presets" id="pg-presets"></div>
  <p class="pg-desc" id="pg-desc"></p>
  <textarea class="pg-editor" id="pg-editor" spellcheck="false"></textarea>
  <div class="pg-bar">
    <button class="pg-btn" id="pg-run">Compile &amp; Run (.wasm)</button>
    <select class="pg-select" id="pg-tier">
      <option value="fast">Tier 0: fast (runtime contract traps ON)</option>
      <option value="release">Tier 1: release (contracts cleanly elided)</option>
    </select>
    <button class="pg-btn sec" id="pg-dl">Download .wasm</button>
  </div>
  <div class="pg-metrics" id="pg-metrics">Click <b>Compile &amp; Run (.wasm)</b> to build and inspect a self-carrying WebAssembly binary.</div>
  <div class="pg-tabs" id="pg-tabs">
    <button class="pg-tab active" data-tab="out">Output &amp; Diagnostics</button>
    <button class="pg-tab" data-tab="bin">Binary Sections &amp; Hex</button>
    <button class="pg-tab" data-tab="idx">Chromatin Index (.karyon.idx)</button>
    <button class="pg-tab" data-tab="view">Human View (karyon view)</button>
    <button class="pg-tab" data-tab="wat">Generated WAT Preview</button>
    <button class="pg-tab" data-tab="patch">Binary-to-Binary Patcher</button>
  </div>
  <div class="pg-panel active" data-panel="out"><div id="pg-out"></div></div>
  <div class="pg-panel" data-panel="bin"><div id="pg-bin"></div></div>
  <div class="pg-panel" data-panel="idx"><div id="pg-idx"></div></div>
  <div class="pg-panel" data-panel="view"><pre class="pg-pre" id="pg-view"></pre></div>
  <div class="pg-panel" data-panel="wat"><pre class="pg-pre" id="pg-wat"></pre></div>
  <div class="pg-panel" data-panel="patch">
    <p class="pg-desc">Edit a single function directly inside the compiled <code>.wasm</code> binary (reconstructed from its custom sections) and rebuild:</p>
    <div class="pg-bar" style="margin-top:0;">
      <select class="pg-select" id="pg-patch-fn"></select>
      <button class="pg-btn" id="pg-patch-go">Rebuild Patched Binary</button>
    </div>
    <textarea class="pg-editor" id="pg-patch-editor" style="min-height:150px;" spellcheck="false"></textarea>
    <div id="pg-patch-status" style="margin-top:10px;"></div>
  </div>
</section>
"""
    anchor = "<h2>The Empirical Numbers</h2>"
    if anchor in article_html:
        article_html = article_html.replace(anchor, playground_widget + "\n" + anchor, 1)
    else:
        article_html += playground_widget

    pg_boot = f"""<script>
{pg_js}
</script>
<script>
(function() {{
  const KP = window.KaryonPlayground;
  const presetsEl = document.getElementById("pg-presets");
  const descEl = document.getElementById("pg-desc");
  const edEl = document.getElementById("pg-editor");
  const tierEl = document.getElementById("pg-tier");
  const dlBtn = document.getElementById("pg-dl");
  const patchGoBtn = document.getElementById("pg-patch-go");
  const metricsEl = document.getElementById("pg-metrics");
  const outEl = document.getElementById("pg-out");
  const binEl = document.getElementById("pg-bin");
  const idxEl = document.getElementById("pg-idx");
  const viewEl = document.getElementById("pg-view");
  const watEl = document.getElementById("pg-wat");
  const patchSel = document.getElementById("pg-patch-fn");
  const patchEd = document.getElementById("pg-patch-editor");
  const patchStat = document.getElementById("pg-patch-status");

  let lastResult = null;
  let selectedSecIdx = 0;
  let compileSeq = 0;

  function esc(s) {{
    return String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
  }}

  function hexDump(bytes, baseOff) {{
    const maxBytes = Math.min(bytes.length, 512);
    const lines = [];
    for (let i = 0; i < maxBytes; i += 16) {{
      const slice = bytes.slice(i, Math.min(i + 16, maxBytes));
      const off = (baseOff + i).toString(16).padStart(6, "0");
      const hex = Array.from(slice).map(b => b.toString(16).padStart(2, "0")).join(" ").padEnd(47, " ");
      const asc = Array.from(slice).map(b => (b >= 32 && b <= 126) ? String.fromCharCode(b) : ".").join("");
      lines.push(`${{off}}  ${{hex}}  |${{asc}}|`);
    }}
    if (bytes.length > maxBytes) lines.push(`... (${{bytes.length - maxBytes}} more bytes)`);
    return lines.join("\\n");
  }}

  function renderBin(res) {{
    const total = res.packedWasm.length;
    const colors = {{ type:"#2563eb", import:"#3b82f6", function:"#1d4ed8", export:"#60a5fa", code:"#1e40af", "karyon.idx":"#d97706", "karyon.ast":"#ea580c", "karyon.prov":"#b45309" }};
    const bar = res.sections.map((s, i) => {{
      const pct = Math.max(4, (s.totalBytes / total) * 100);
      const col = colors[s.name] || (s.runtimeLoaded ? "#3b82f6" : "#d97706");
      return `<div class="pg-sec-seg" data-sidx="${{i}}" style="width:${{pct}}%;background:${{col}}" title="${{s.name}}: ${{s.totalBytes}} B">${{s.name}}</div>`;
    }}).join("");

    const rows = res.sections.map((s, i) => `
      <tr data-sidx="${{i}}" class="${{i === selectedSecIdx ? "sel" : ""}}">
        <td><b>${{esc(s.name)}}</b></td>
        <td>0x${{s.id.toString(16).padStart(2,"0")}}</td>
        <td>0x${{s.offset.toString(16).padStart(4,"0")}}</td>
        <td>${{s.totalBytes}} B</td>
        <td><span class="pg-badge ${{s.runtimeLoaded ? "load" : "nonload"}}">${{s.runtimeLoaded ? "VM Loaded" : "Custom Section"}}</span></td>
      </tr>`).join("");

    const sel = res.sections[selectedSecIdx] || res.sections[0];
    binEl.innerHTML = `
      <div class="pg-sec-bar">${{bar}}</div>
      <table class="pg-sec-table">
        <thead><tr><th>Section</th><th>ID</th><th>Offset</th><th>Size</th><th>Section Type</th></tr></thead>
        <tbody>${{rows}}</tbody>
      </table>
      <div style="font-size:12px;color:var(--muted);margin-bottom:6px;">Hex dump of <code>${{esc(sel.name)}}</code> (${{sel.totalBytes}} bytes at file offset 0x${{sel.offset.toString(16)}}):</div>
      <pre class="pg-pre">${{esc(hexDump(sel.rawSection, sel.offset))}}</pre>
    `;
    binEl.querySelectorAll("[data-sidx]").forEach(el => {{
      el.addEventListener("click", () => {{ selectedSecIdx = Number(el.dataset.sidx); renderBin(res); }});
    }});
  }}

  async function renderIdx(res) {{
    const {{ idx, prov }} = KP.readIndexOnly(res.packedWasm);
    const cards = idx.functions.map(f => {{
      const ps = f.params.map(([p,t]) => `${{p}}: ${{t}}`).join(", ");
      const eff = f.effects.length ? f.effects.join(" ") : "pure";
      const contracts = [...f.pre.map(x => `pre:${{x}}`), ...f.post.map(x => `post:${{x}}`)].join(" | ");
      return `<div class="pg-fn-card">
        <div class="pg-fn-top">
          <span><b>${{esc(f.name)}}</b>(${{esc(ps)}}) &rarr; <code>${{esc(f.ret)}}</code> &nbsp;<span style="color:var(--accent)">#${{esc(f.hash.slice(0,12))}}</span> &nbsp;<code>[${{esc(eff)}}]</code></span>
          <span>
            <button class="pg-mini-btn" data-unfold="${{esc(f.name)}}">Unfold (${{f.ast_len}} B)</button>
            <button class="pg-mini-btn" data-pickpatch="${{esc(f.name)}}">Patch Fn</button>
          </span>
        </div>
        ${{contracts ? `<div style="font-size:12px;color:var(--muted);margin-top:4px;font-family:ui-monospace,monospace;">${{esc(contracts)}}</div>` : ""}}
        <pre class="pg-pre" id="unfold-${{esc(f.name)}}" style="display:none;margin-top:8px;"></pre>
      </div>`;
    }}).join("");

    idxEl.innerHTML = `
      <div style="font-size:12.5px;color:var(--muted);margin-bottom:8px;">
        Read directly from <code>karyon.idx</code> without decompressing any function bodies (<code>${{prov.ast_compression}}</code> slices, ${{prov.ast_compressed_bytes}} B total AST).
        Merkle root: <code>#${{esc(prov.merkle_root.slice(0,16))}}...</code> | Clean Wasm SHA-256: <code>${{esc(prov.clean_wasm_sha256.slice(0,16))}}...</code>
      </div>
      ${{cards}}
    `;
    idxEl.querySelectorAll("[data-unfold]").forEach(btn => {{
      btn.addEventListener("click", async () => {{
        const gen = compileSeq;
        const fn = btn.dataset.unfold;
        const pre = document.getElementById("unfold-" + fn);
        if (pre.style.display === "none") {{
          const u = await KP.unfoldSingleFn(res.packedWasm, fn);
          if (gen !== compileSeq) return;
          pre.textContent = `// Lazily decompressed ${{u.bytesRead}} of ${{u.totalAstBytes}} compressed bytes\\n${{u.src}}`;
          pre.style.display = "block";
          btn.textContent = "Fold";
        }} else {{
          pre.style.display = "none";
          const entry = idx.functions.find(x => x.name === fn);
          btn.textContent = `Unfold (${{entry ? entry.ast_len : "?"}} B)`;
        }}
      }});
    }});
    idxEl.querySelectorAll("[data-pickpatch]").forEach(btn => {{
      btn.addEventListener("click", async () => {{
        const gen = compileSeq;
        const fn = btn.dataset.pickpatch;
        patchSel.value = fn;
        const u = await KP.unfoldSingleFn(res.packedWasm, fn);
        if (gen !== compileSeq) return;
        patchEd.value = u.src;
        switchTab("patch");
      }});
    }});

    patchSel.innerHTML = '<option value="">-- Choose a function to unfold --</option>' + idx.functions.map(f => `<option value="${{esc(f.name)}}">${{esc(f.name)}} (#${{esc(f.hash.slice(0,12))}})</option>`).join("");
    patchEd.value = "";
    patchEd.placeholder = "Choose a function above (or click 'Patch Fn' in the Chromatin Index) to lazily unfold it from karyon.ast.";
    patchSel.onchange = async () => {{
      const gen = compileSeq;
      if (!lastResult || !patchSel.value) {{ patchEd.value = ""; return; }}
      const u = await KP.unfoldSingleFn(lastResult.packedWasm, patchSel.value);
      if (gen !== compileSeq) return;
      patchEd.value = u.src;
    }};
  }}

  function switchTab(name) {{
    document.querySelectorAll(".pg-tab").forEach(t => t.classList.toggle("active", t.dataset.tab === name));
    document.querySelectorAll(".pg-panel").forEach(p => p.classList.toggle("active", p.dataset.panel === name));
  }}

  document.getElementById("pg-tabs").addEventListener("click", (e) => {{
    if (e.target.dataset && e.target.dataset.tab) switchTab(e.target.dataset.tab);
  }});

  function clearStaleState() {{
    lastResult = null;
    dlBtn.disabled = true;
    patchGoBtn.disabled = true;
    patchSel.innerHTML = "";
    patchEd.value = "";
    binEl.innerHTML = '<div style="font-size:13px;color:var(--muted);">No compiled binary (fix error first).</div>';
    idxEl.innerHTML = '<div style="font-size:13px;color:var(--muted);">No compiled binary (fix error first).</div>';
    viewEl.textContent = "";
    watEl.textContent = "";
  }}

  function renderRunOutput(res) {{
    if (res.trapError) {{
      return `<div class="pg-err"><b>Tier-0 Contract Trap Triggered (exit 101):</b><pre class="pg-pre" style="margin-top:8px;">${{esc(JSON.stringify(res.trapError, null, 2))}}</pre></div>`;
    }}
    if (res.runtimeError) {{
      return `<div class="pg-err"><b>WebAssembly Runtime Error:</b><pre class="pg-pre" style="margin-top:8px;">${{esc(res.runtimeError)}}</pre></div>`;
    }}
    const outTxt = res.stdout.length ? res.stdout.join("\\n") : "(no stdout)";
    const exitNote = String(res.exitCode) !== String(res.posixExitCode) ? `${{esc(String(res.exitCode))}} (POSIX 8-bit: ${{res.posixExitCode}})` : esc(String(res.exitCode));
    return `<div style="font-size:12.5px;color:var(--muted);margin-bottom:6px;">Executed self-carrying <code>.wasm</code> binary in browser WebAssembly VM (main return: ${{exitNote}}):</div><pre class="pg-pre">${{esc(outTxt)}}</pre>`;
  }}

  async function runSource(src) {{
    const seq = ++compileSeq;
    patchStat.innerHTML = "";
    try {{
      const res = await KP.buildAndRun(src, tierEl.value);
      if (seq !== compileSeq) return;
      lastResult = res;
      dlBtn.disabled = false;
      patchGoBtn.disabled = false;
      const astSec = res.sections.find(s => s.name === "karyon.ast");
      const codeSec = res.sections.find(s => s.name === "code");
      metricsEl.innerHTML = `
        <span>Check: <b>${{res.timings.checkMs}} ms</b></span>
        <span>Build .wasm: <b>${{res.timings.buildMs}} ms</b></span>
        <span>Wasm Run: <b>${{res.timings.runMs}} ms</b></span>
        <span>Binary: <b>${{res.packedWasm.length}} B</b> (code ${{codeSec.totalBytes}} B, ast ${{astSec.data.length}} B)</span>
        <span>Merkle: <b>#${{res.mod.merkleRoot.slice(0,12)}}</b></span>
      `;
      outEl.innerHTML = renderRunOutput(res);
      selectedSecIdx = res.sections.findIndex(s => s.name === "karyon.ast");
      if (selectedSecIdx < 0) selectedSecIdx = 0;
      renderBin(res);
      await renderIdx(res);
      viewEl.textContent = res.pseudo;
      watEl.textContent = res.wat;
    }} catch (err) {{
      if (seq !== compileSeq) return;
      clearStaleState();
      const isStatic = Boolean(err && err.diagnostics);
      const diags = isStatic ? err.diagnostics : [{{ code: "E_RUNTIME", message: String(err) }}];
      metricsEl.innerHTML = `<span style="color:#ef4444;"><b>${{isStatic ? "Compilation rejected statically" : "WebAssembly build/runtime error"}}</b> (${{diags.length}} diagnostic${{diags.length > 1 ? "s" : ""}})</span>`;
      outEl.innerHTML = `<div class="pg-err"><b>${{isStatic ? "Static Checker Output (JSON):" : "Runtime / Emitter Error:"}}</b><pre class="pg-pre" style="margin-top:8px;">${{esc(JSON.stringify({{ ok: false, errors: diags }}, null, 2))}}</pre></div>`;
      switchTab("out");
    }}
  }}

  const keys = Object.keys(KP.EXAMPLES);
  presetsEl.innerHTML = keys.map((k, i) => `<button class="pg-pill ${{i===0?"active":""}}" data-preset="${{k}}">${{esc(KP.EXAMPLES[k].label)}}</button>`).join("");
  function loadPreset(k) {{
    document.querySelectorAll(".pg-pill").forEach(p => p.classList.toggle("active", p.dataset.preset === k));
    descEl.textContent = KP.EXAMPLES[k].desc;
    edEl.value = KP.EXAMPLES[k].code;
    runSource(edEl.value);
  }}
  presetsEl.addEventListener("click", (e) => {{
    if (e.target.dataset && e.target.dataset.preset) loadPreset(e.target.dataset.preset);
  }});

  document.getElementById("pg-run").addEventListener("click", () => runSource(edEl.value));
  tierEl.addEventListener("change", () => runSource(edEl.value));

  dlBtn.addEventListener("click", () => {{
    if (!lastResult) return;
    const blob = new Blob([lastResult.packedWasm], {{ type: "application/wasm" }});
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${{lastResult.mod.name}}.karyon.wasm`;
    a.click();
    URL.revokeObjectURL(url);
  }});

  patchGoBtn.addEventListener("click", async () => {{
    if (!lastResult || !patchSel.value) return;
    const seq = ++compileSeq;
    const prevHash = lastResult.mod.merkleRoot;
    const targetWasm = lastResult.packedWasm;
    const targetFn = patchSel.value;
    const targetSrc = patchEd.value;
    try {{
      const patched = await KP.patchBinary(targetWasm, targetFn, targetSrc, tierEl.value);
      if (seq !== compileSeq) return;
      lastResult = patched;
      edEl.value = patched.canonSrc;
      const astSec = patched.sections.find(s => s.name === "karyon.ast");
      const codeSec = patched.sections.find(s => s.name === "code");
      metricsEl.innerHTML = `
        <span>Rebuilt: <b>${{patched.timings.buildMs}} ms</b></span>
        <span>Wasm Run: <b>${{patched.timings.runMs}} ms</b></span>
        <span>Binary: <b>${{patched.packedWasm.length}} B</b> (code ${{codeSec.totalBytes}} B, ast ${{astSec.data.length}} B)</span>
        <span>Merkle: <b>#${{patched.mod.merkleRoot.slice(0,12)}}</b></span>
      `;
      if (patched.trapError || patched.runtimeError) {{
        patchStat.innerHTML = renderRunOutput(patched);
      }} else {{
        patchStat.innerHTML = `<div style="font-size:13px;padding:10px 12px;border-radius:8px;background:var(--accent-soft);border:1px solid var(--accent);">
          <b>Binary-to-binary rebuild succeeded!</b> Merkle root updated: <code>#${{prevHash.slice(0,12)}}</code> &rarr; <code>#${{patched.mod.merkleRoot.slice(0,12)}}</code>.
          New stdout: <code>${{esc(patched.stdout.join(" ") || "(no stdout)")}}</code>
        </div>`;
      }}
      renderBin(patched);
      await renderIdx(patched);
      viewEl.textContent = patched.pseudo;
      watEl.textContent = patched.wat;
      outEl.innerHTML = renderRunOutput(patched);
    }} catch (err) {{
      if (seq !== compileSeq) return;
      const diags = err && err.diagnostics ? err.diagnostics : [{{ code: "E_PATCH", message: String(err) }}];
      patchStat.innerHTML = `<div class="pg-err"><b>Patch rejected:</b><pre class="pg-pre" style="margin-top:6px;">${{esc(JSON.stringify({{ ok: false, errors: diags }}, null, 2))}}</pre></div>`;
    }}
  }});

  loadPreset("sieve");
}})();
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
  /* Interactive Karyon -> Wasm Playground */
  .playground {{
    margin: 32px -24px;
    padding: 22px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 14px;
    box-shadow: 0 8px 30px rgba(0,0,0,0.05);
  }}
  @media (max-width: 820px) {{ .playground {{ margin: 28px 0; padding: 16px; }} }}
  .pg-head {{ display: flex; justify-content: space-between; align-items: baseline; gap: 12px; flex-wrap: wrap; margin-bottom: 12px; }}
  .pg-title {{ font-size: 1.08rem; font-weight: 750; letter-spacing: -0.01em; }}
  .pg-sub {{ font-size: 13px; color: var(--muted); }}
  .pg-presets {{ display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 12px; }}
  .pg-pill {{
    font-size: 12.5px; padding: 5px 10px; border-radius: 999px; cursor: pointer;
    border: 1px solid var(--border); background: var(--bg); color: var(--ink);
    font-family: inherit; transition: all 0.12s;
  }}
  .pg-pill:hover {{ border-color: var(--accent); color: var(--accent); }}
  .pg-pill.active {{ background: var(--accent); color: #fff; border-color: var(--accent); font-weight: 600; }}
  .pg-desc {{ font-size: 13px; color: var(--muted); margin: 0 0 10px; }}
  .pg-editor {{
    width: 100%; min-height: 250px; padding: 14px 16px; border-radius: 10px;
    border: 1px solid var(--border); background: var(--code-bg); color: var(--code-ink);
    font-family: "JetBrains Mono", "Fira Code", ui-monospace, monospace; font-variant-ligatures: none;
    font-size: 13.5px; line-height: 1.5; resize: vertical; tab-size: 2;
  }}
  .pg-bar {{ display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin: 12px 0; }}
  .pg-btn {{
    padding: 8px 16px; border-radius: 8px; border: 1px solid var(--accent);
    background: var(--accent); color: #fff; font-weight: 650; font-size: 13.5px;
    cursor: pointer; font-family: inherit;
  }}
  .pg-btn:disabled {{ opacity: 0.45; cursor: not-allowed; }}
  .pg-btn:hover:not(:disabled) {{ filter: brightness(1.08); }}
  .pg-btn.sec {{ background: var(--bg); color: var(--ink); border-color: var(--border); font-weight: 500; }}
  .pg-btn.sec:hover:not(:disabled) {{ border-color: var(--accent); color: var(--accent); }}
  .pg-select {{
    padding: 7px 10px; border-radius: 8px; border: 1px solid var(--border);
    background: var(--bg); color: var(--ink); font-size: 13px; font-family: inherit;
  }}
  .pg-metrics {{
    display: flex; flex-wrap: wrap; gap: 14px; font-size: 12.5px; color: var(--muted);
    padding: 9px 12px; border-radius: 8px; background: var(--bg); border: 1px solid var(--border);
    margin-bottom: 12px; font-family: ui-monospace, monospace;
  }}
  .pg-metrics b {{ color: var(--ink); }}
  .pg-tabs {{ display: flex; gap: 4px; border-bottom: 1px solid var(--border); margin-bottom: 12px; flex-wrap: wrap; }}
  .pg-tab {{
    background: transparent; border: none; border-bottom: 2px solid transparent;
    padding: 8px 12px; font-size: 13px; font-weight: 600; color: var(--muted);
    cursor: pointer; font-family: inherit;
  }}
  .pg-tab.active {{ color: var(--accent); border-bottom-color: var(--accent); }}
  .pg-panel {{ display: none; }}
  .pg-panel.active {{ display: block; }}
  .pg-pre {{
    margin: 0; padding: 14px 16px; border-radius: 8px; overflow-x: auto;
    background: var(--code-bg); color: var(--code-ink); font-size: 13px; line-height: 1.48;
    font-family: "JetBrains Mono", "Fira Code", ui-monospace, monospace; font-variant-ligatures: none;
  }}
  .pg-err {{
    padding: 12px 14px; border-radius: 8px; border: 1px solid #ef4444;
    background: color-mix(in srgb, #ef4444 9%, var(--surface)); font-size: 13.5px;
  }}
  .pg-sec-bar {{ display: flex; height: 26px; border-radius: 7px; overflow: hidden; margin-bottom: 12px; gap: 2px; }}
  .pg-sec-seg {{
    display: flex; align-items: center; justify-content: center; color: #fff;
    font-size: 11px; font-weight: 650; font-family: ui-monospace, monospace;
    cursor: pointer; overflow: hidden; white-space: nowrap; padding: 0 4px;
  }}
  .pg-sec-table {{ width: 100%; border-collapse: collapse; font-size: 13px; margin-bottom: 12px; }}
  .pg-sec-table th, .pg-sec-table td {{ padding: 7px 10px; border-bottom: 1px solid var(--border); text-align: left; }}
  .pg-sec-table tr {{ cursor: pointer; }}
  .pg-sec-table tr.sel {{ background: var(--accent-soft); }}
  .pg-badge {{ font-size: 11px; padding: 2px 7px; border-radius: 999px; font-weight: 600; }}
  .pg-badge.load {{ background: #dbeafe; color: #1e40af; }}
  .pg-badge.nonload {{ background: #ffedd5; color: #9a3412; }}
  .pg-fn-card {{
    padding: 10px 12px; border: 1px solid var(--border); border-radius: 8px;
    margin-bottom: 8px; background: var(--bg); font-size: 13.5px;
  }}
  .pg-fn-top {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }}
  .pg-mini-btn {{
    font-size: 12px; padding: 4px 9px; border-radius: 6px; border: 1px solid var(--border);
    background: var(--surface); color: var(--ink); cursor: pointer; font-family: inherit;
  }}
  .pg-mini-btn:hover {{ border-color: var(--accent); color: var(--accent); }}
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
