/* Karyon Browser Playground: Client-side Karyon -> Self-Carrying WebAssembly (.wasm) Compiler & Binary Inspector
 * Note: This is an independent JavaScript -> WebAssembly implementation mirroring Karyon's language semantics
 * and self-carrying custom-section container architecture (separate from the native Python -> LLVM IR -> ELF64 toolchain). */
(function (globalScope) {
  "use strict";

  const VALID_TYPES = new Set(["i64", "f64", "u8", "bool", "void", "buf_u8", "buf_f64"]);
  const VALID_EFFECTS = new Set(["alloc", "io", "write"]);
  const BIN_ARITH = new Set(["+", "-", "*", "/", "%"]);
  const BIN_CMP = new Set(["<", "<=", ">", ">=", "==", "!="]);
  const BIN_LOGIC = new Set(["&&", "||"]);
  const UNARY_OPS = new Set(["!", "neg", "i2f", "f2i", "i2u8", "u82i"]);
  const RESERVED = new Set([
    "mod", "fn", "pre", "post", "let", "mut", "set", "if", "while", "for", "do", "ret",
    "true", "false", "res", "new_u8", "new_f64", "free", "get", "put", "print_i64", "print_f64",
    ...VALID_TYPES, ...VALID_EFFECTS, ...UNARY_OPS,
  ]);
  const IDENT_RE = /^[A-Za-z_][A-Za-z0-9_]*$/;

  function tokenize(src) {
    const tokens = [];
    let pos = 0;
    const n = src.length;
    while (pos < n) {
      while (pos < n && /\s/.test(src[pos])) pos++;
      if (pos >= n) break;
      if (src[pos] === ";") { while (pos < n && src[pos] !== "\n") pos++; continue; }
      if (src[pos] === "(" || src[pos] === ")") { tokens.push({ kind: src[pos], val: src[pos] }); pos++; continue; }
      const rest = src.slice(pos);
      let m = rest.match(/^-?(?:\d+\.\d+(?:[eE][+-]?\d+)?|\d+[eE][+-]?\d+)(?=$|[\s();])/);
      if (m) { tokens.push({ kind: "FLOAT", val: m[0] }); pos += m[0].length; continue; }
      m = rest.match(/^-?\d+(?=$|[\s();])/);
      if (m) { tokens.push({ kind: "INT", val: m[0] }); pos += m[0].length; continue; }
      m = rest.match(/^[^\s();]+/);
      if (m) { tokens.push({ kind: "SYM", val: m[0] }); pos += m[0].length; continue; }
      throw { diagnostics: [{ code: "E_LEX", fn: "<module>", message: `Unexpected character at offset ${pos}` }] };
    }
    return tokens;
  }

  function parseSexpr(src) {
    const tokens = tokenize(src);
    let idx = 0;
    function readOne() {
      if (idx >= tokens.length) throw { diagnostics: [{ code: "E_PARSE", fn: "<module>", message: "Unexpected EOF" }] };
      const t = tokens[idx++];
      if (t.kind === "(") {
        const list = [];
        while (idx < tokens.length && tokens[idx].kind !== ")") list.push(readOne());
        if (idx >= tokens.length) throw { diagnostics: [{ code: "E_PARSE", fn: "<module>", message: "Unclosed '('" }] };
        idx++;
        return list;
      }
      if (t.kind === ")") throw { diagnostics: [{ code: "E_PARSE", fn: "<module>", message: "Unexpected ')'" }] };
      if (t.kind === "INT") {
        const b = BigInt(t.val);
        if (b < -(1n << 63n) || b > (1n << 63n) - 1n) throw { diagnostics: [{ code: "E_LEX", fn: "<module>", message: `i64 overflow: ${t.val}` }] };
        return { k: "int", v: b };
      }
      if (t.kind === "FLOAT") {
        const fv = parseFloat(t.val);
        if (!Number.isFinite(fv)) throw { diagnostics: [{ code: "E_LEX", fn: "<module>", message: `Non-finite float literal: ${t.val}` }] };
        return { k: "float", v: fv };
      }
      if (t.val === "true") return { k: "bool", v: true };
      if (t.val === "false") return { k: "bool", v: false };
      return { k: "sym", v: t.val };
    }
    const forms = [];
    while (idx < tokens.length) forms.push(readOne());
    return forms;
  }

  function formatFloat(v) {
    if (Object.is(v, -0)) return "-0.0";
    if (v === 0) return "0.0";
    const sign = v < 0 ? "-" : "";
    const abs = Math.abs(v);
    const raw = String(abs);
    // Parse shortest round-trip IEEE-754 decimal into (digits, exp10) matching Python repr(float)
    let digits, exp10;
    const eIdx = raw.search(/[eE]/);
    if (eIdx !== -1) {
      const mant = raw.slice(0, eIdx);
      const exp = parseInt(raw.slice(eIdx + 1), 10);
      const dot = mant.indexOf(".");
      if (dot === -1) {
        digits = mant;
        exp10 = exp;
      } else {
        digits = mant.slice(0, dot) + mant.slice(dot + 1);
        exp10 = exp + dot - 1;
      }
    } else {
      const dot = raw.indexOf(".");
      if (dot === -1) {
        digits = raw;
        exp10 = raw.length - 1;
      } else {
        const stripped = raw.slice(0, dot) + raw.slice(dot + 1);
        const firstNz = stripped.search(/[1-9]/);
        digits = stripped.slice(firstNz);
        exp10 = dot - 1 - firstNz;
      }
    }
    digits = digits.replace(/0+$/, "") || "0";
    if (exp10 < -4 || exp10 >= 16) {
      const m = digits.length === 1 ? digits : `${digits[0]}.${digits.slice(1)}`;
      const es = exp10 < 0 ? "-" : "+";
      const ea = String(Math.abs(exp10)).padStart(2, "0");
      return `${sign}${m}e${es}${ea}`;
    }
    if (exp10 < 0) {
      return `${sign}0.${"0".repeat(-exp10 - 1)}${digits}`;
    }
    const intLen = exp10 + 1;
    if (digits.length <= intLen) {
      return `${sign}${digits}${"0".repeat(intLen - digits.length)}.0`;
    }
    return `${sign}${digits.slice(0, intLen)}.${digits.slice(intLen)}`;
  }

  function toCanon(e) {
    if (Array.isArray(e)) return "(" + e.map(toCanon).join(" ") + ")";
    if (e.k === "int") return e.v.toString();
    if (e.k === "float") return formatFloat(e.v);
    if (e.k === "bool") return e.v ? "true" : "false";
    return e.v;
  }

  function checkIdent(name, kind, fn) {
    if (!IDENT_RE.test(name) || RESERVED.has(name)) {
      throw { diagnostics: [{ code: "E_NAME", fn, node: name, message: `Invalid or reserved ${kind} name '${name}'` }] };
    }
  }

  function parseFnDef(form) {
    if (!Array.isArray(form) || form.length < 6 || form[0].k !== "sym" || form[0].v !== "fn" || form[1].k !== "sym") {
      throw { diagnostics: [{ code: "E_PARSE", fn: "<module>", message: "Expected (fn <name> (<params>) <ret> (<effects>) <body...>)" }] };
    }
    const name = form[1].v;
    checkIdent(name, "function", name);
    if (!Array.isArray(form[2])) throw { diagnostics: [{ code: "E_PARSE", fn: name, message: "Params must be a list" }] };
    const params = [], seen = new Set();
    for (const p of form[2]) {
      if (!Array.isArray(p) || p.length !== 2 || p[0].k !== "sym" || p[1].k !== "sym") {
        throw { diagnostics: [{ code: "E_PARSE", fn: name, message: "Each param must be (<name> <type>)" }] };
      }
      checkIdent(p[0].v, "parameter", name);
      if (!VALID_TYPES.has(p[1].v) || p[1].v === "void") throw { diagnostics: [{ code: "E_TYPE", fn: name, message: `Invalid param type '${p[1].v}'` }] };
      if (seen.has(p[0].v)) throw { diagnostics: [{ code: "E_NAME", fn: name, message: `Duplicate param '${p[0].v}'` }] };
      seen.add(p[0].v);
      params.push([p[0].v, p[1].v]);
    }
    if (form[3].k !== "sym" || !VALID_TYPES.has(form[3].v)) throw { diagnostics: [{ code: "E_TYPE", fn: name, message: `Invalid return type '${toCanon(form[3])}'` }] };
    const retType = form[3].v;
    if (name === "main" && (params.length > 0 || (retType !== "i64" && retType !== "void"))) {
      throw { diagnostics: [{ code: "E_TYPE", fn: name, message: "Entrypoint 'main' must take () and return i64 or void" }] };
    }
    if (!Array.isArray(form[4])) throw { diagnostics: [{ code: "E_EFFECT", fn: name, message: "Effects must be a list e.g. () or (alloc write io)" }] };
    const effects = [];
    for (const ef of form[4]) {
      if (ef.k !== "sym" || !VALID_EFFECTS.has(ef.v)) throw { diagnostics: [{ code: "E_EFFECT", fn: name, message: `Unknown effect '${toCanon(ef)}'`, expected: "alloc | io | write" }] };
      if (!effects.includes(ef.v)) effects.push(ef.v);
    }
    effects.sort();
    const pres = [], posts = [], body = [];
    let inBody = false;
    for (const item of form.slice(5)) {
      const isC = Array.isArray(item) && item.length === 2 && item[0].k === "sym" && (item[0].v === "pre" || item[0].v === "post");
      if (isC) {
        if (inBody) throw { diagnostics: [{ code: "E_PARSE", fn: name, message: "Contracts (pre/post) must precede body expressions" }] };
        if (item[0].v === "pre") pres.push(item[1]); else posts.push(item[1]);
      } else { inBody = true; body.push(item); }
    }
    if (!body.length) throw { diagnostics: [{ code: "E_PARSE", fn: name, message: "Empty function body" }] };
    return { name, params, retType, effects, pres, posts, body, raw: form, hash: "", exprTypes: new Map() };
  }

  function parseModule(src) {
    const forms = parseSexpr(src);
    if (forms.length !== 1 || !Array.isArray(forms[0]) || forms[0].length < 3 || forms[0][0].k !== "sym" || forms[0][0].v !== "mod" || forms[0][1].k !== "sym") {
      throw { diagnostics: [{ code: "E_PARSE", fn: "<module>", message: "Expected single top-level (mod <name> <fn...>)" }] };
    }
    const name = forms[0][1].v;
    checkIdent(name, "module", "<module>");
    const fns = [], fnMap = new Map();
    for (const f of forms[0].slice(2)) {
      const fn = parseFnDef(f);
      if (fnMap.has(fn.name)) throw { diagnostics: [{ code: "E_NAME", fn: fn.name, message: `Duplicate function '${fn.name}'` }] };
      fns.push(fn); fnMap.set(fn.name, fn);
    }
    return { name, fns, fnMap, merkleRoot: "" };
  }

  function alwaysReturns(e) {
    if (!Array.isArray(e) || !e.length || e[0].k !== "sym") return false;
    if (e[0].v === "ret") return true;
    if (e[0].v === "if" && e.length === 4) return alwaysReturns(e[2]) && alwaysReturns(e[3]);
    if (e[0].v === "do") return e.slice(1).some(alwaysReturns);
    return false;
  }

  function checkModule(mod) {
    const errors = [];
    for (const fn of mod.fns) {
      const allowed = new Set(fn.effects);
      const scopes = [new Map()];
      for (const [p, t] of fn.params) scopes[0].set(p, { type: t, mut: false });
      const lookup = (v) => { for (let i = scopes.length - 1; i >= 0; i--) if (scopes[i].has(v)) return scopes[i].get(v); return null; };
      const reqEff = (eff, node, inC) => {
        if (inC) errors.push({ code: "E_CONTRACT_EFFECT", fn: fn.name, node: toCanon(node), expected: "pure", actual: eff, message: `Contracts must be pure; '${eff}' forbidden` });
        else if (!allowed.has(eff)) errors.push({ code: "E_EFFECT", fn: fn.name, node: toCanon(node), expected: eff, actual: JSON.stringify(fn.effects), message: `Operation requires effect '${eff}' not declared in function signature` });
      };
      const checkExpr = (e, inC = false, allowRes = false) => { const t = _check(e, inC, allowRes); fn.exprTypes.set(e, t); return t; };

      function _check(e, inC, allowRes) {
        if (!Array.isArray(e)) {
          if (e.k === "int") return "i64";
          if (e.k === "float") return "f64";
          if (e.k === "bool") return "bool";
          if (allowRes && e.v === "res") {
            if (fn.retType === "void") { errors.push({ code: "E_CONTRACT", fn: fn.name, message: "Void fn has no 'res'" }); return "i64"; }
            return fn.retType;
          }
          const f = lookup(e.v);
          if (!f) { errors.push({ code: "E_UNDEF", fn: fn.name, node: e.v, message: `Undefined variable '${e.v}'` }); return "i64"; }
          return f.type;
        }
        if (!e.length || e[0].k !== "sym") { errors.push({ code: "E_PARSE", fn: fn.name, node: toCanon(e), message: "Invalid call" }); return "void"; }
        const op = e[0].v, a = e.slice(1);
        if (op === "let" || op === "mut") {
          if (inC) { errors.push({ code: "E_CONTRACT", fn: fn.name, message: `'${op}' forbidden in contracts` }); return "void"; }
          if ((a.length === 2 || a.length === 3) && a[0].k === "sym") {
            const vn = a[0].v;
            if (!IDENT_RE.test(vn) || RESERVED.has(vn)) errors.push({ code: "E_NAME", fn: fn.name, node: vn, message: `Invalid/reserved var '${vn}'` });
            if (a.length === 2) {
              const vt = checkExpr(a[1]);
              if (vt === "void") errors.push({ code: "E_TYPE", fn: fn.name, message: `Cannot bind void to '${vn}'` });
              scopes[scopes.length - 1].set(vn, { type: vt, mut: op === "mut" });
              return "void";
            }
            const ann = a[1].v;
            if (!VALID_TYPES.has(ann) || ann === "void") { errors.push({ code: "E_TYPE", fn: fn.name, message: `Invalid type '${ann}'` }); return "void"; }
            const vt = checkExpr(a[2]);
            if (vt !== ann) errors.push({ code: "E_TYPE", fn: fn.name, expected: ann, actual: vt, message: `Binding '${vn}' mismatch` });
            scopes[scopes.length - 1].set(vn, { type: ann, mut: op === "mut" });
            return "void";
          }
          errors.push({ code: "E_PARSE", fn: fn.name, message: `Malformed '${op}'` }); return "void";
        }
        if (op === "set") {
          if (inC || a.length !== 2 || a[0].k !== "sym") { errors.push({ code: "E_PARSE", fn: fn.name, message: "Expected (set <var> <expr>)" }); return "void"; }
          const f = lookup(a[0].v);
          if (!f) { errors.push({ code: "E_UNDEF", fn: fn.name, node: a[0].v, message: `Undefined '${a[0].v}'` }); return "void"; }
          if (!f.mut) errors.push({ code: "E_IMMUT", fn: fn.name, node: toCanon(e), message: `Cannot mutate immutable binding '${a[0].v}' (use 'mut')` });
          const rt = checkExpr(a[1]);
          if (rt !== f.type) errors.push({ code: "E_TYPE", fn: fn.name, expected: f.type, actual: rt, message: `Assignment mismatch` });
          return "void";
        }
        if (BIN_ARITH.has(op)) {
          if (a.length !== 2) { errors.push({ code: "E_ARITY", fn: fn.name, message: `'${op}' expects 2 args` }); return "i64"; }
          const t1 = checkExpr(a[0], inC, allowRes), t2 = checkExpr(a[1], inC, allowRes);
          const ok = op === "%" ? (t1 === "i64" && t2 === "i64") : ((t1 === "i64" || t1 === "f64") && t1 === t2);
          if (!ok) errors.push({ code: "E_TYPE", fn: fn.name, node: toCanon(e), expected: op === "%" ? "i64" : "matching i64|f64", actual: `(${t1}, ${t2})`, message: `Operator '${op}' type mismatch` });
          return (t1 === "f64" && op !== "%") ? "f64" : "i64";
        }
        if (BIN_CMP.has(op)) {
          if (a.length !== 2) { errors.push({ code: "E_ARITY", fn: fn.name, message: `'${op}' expects 2 args` }); return "bool"; }
          const t1 = checkExpr(a[0], inC, allowRes), t2 = checkExpr(a[1], inC, allowRes);
          const valid = (op === "==" || op === "!=") ? new Set(["i64", "f64", "u8", "bool"]) : new Set(["i64", "f64", "u8"]);
          if (!valid.has(t1) || t1 !== t2) errors.push({ code: "E_TYPE", fn: fn.name, node: toCanon(e), expected: t1, actual: `(${t1}, ${t2})`, message: `Comparison '${op}' mismatch` });
          return "bool";
        }
        if (BIN_LOGIC.has(op)) {
          if (a.length !== 2) { errors.push({ code: "E_ARITY", fn: fn.name, message: `'${op}' expects 2 args` }); return "bool"; }
          const t1 = checkExpr(a[0], inC, allowRes), t2 = checkExpr(a[1], inC, allowRes);
          if (t1 !== "bool" || t2 !== "bool") errors.push({ code: "E_TYPE", fn: fn.name, expected: "(bool, bool)", actual: `(${t1}, ${t2})`, message: `'${op}' requires bool` });
          return "bool";
        }
        if (UNARY_OPS.has(op)) {
          if (a.length !== 1) { errors.push({ code: "E_ARITY", fn: fn.name, message: `'${op}' expects 1 arg` }); return "i64"; }
          const t1 = checkExpr(a[0], inC, allowRes);
          if (op === "!") { if (t1 !== "bool") errors.push({ code: "E_TYPE", fn: fn.name, expected: "bool", actual: t1, message: "'!' expects bool" }); return "bool"; }
          if (op === "neg") { if (t1 !== "i64" && t1 !== "f64") errors.push({ code: "E_TYPE", fn: fn.name, expected: "i64|f64", actual: t1, message: "'neg' expects numeric" }); return t1 === "f64" ? "f64" : "i64"; }
          const cmap = { i2f: ["i64", "f64"], f2i: ["f64", "i64"], i2u8: ["i64", "u8"], u82i: ["u8", "i64"] };
          const [st, dt] = cmap[op];
          if (t1 !== st) errors.push({ code: "E_TYPE", fn: fn.name, node: toCanon(e), expected: st, actual: t1, message: `Cast '${op}' expects ${st}` });
          return dt;
        }
        if (op === "if") {
          if (a.length !== 2 && a.length !== 3) { errors.push({ code: "E_ARITY", fn: fn.name, message: "'if' expects 2 or 3 args" }); return "void"; }
          const ct = checkExpr(a[0], inC, allowRes);
          if (ct !== "bool") errors.push({ code: "E_TYPE", fn: fn.name, expected: "bool", actual: ct, message: "'if' cond must be bool" });
          scopes.push(new Map()); const tt = checkExpr(a[1], inC, allowRes); scopes.pop();
          if (a.length === 3) {
            scopes.push(new Map()); const et = checkExpr(a[2], inC, allowRes); scopes.pop();
            const tr = alwaysReturns(a[1]), er = alwaysReturns(a[2]);
            if (tr && er) return "void";
            if (tr) return et;
            if (er) return tt;
            if (tt !== et) errors.push({ code: "E_TYPE", fn: fn.name, expected: tt, actual: et, message: "'if' branch types differ" });
            return tt;
          }
          if (tt !== "void" && !alwaysReturns(a[1])) errors.push({ code: "E_TYPE", fn: fn.name, expected: "void", actual: tt, message: "Single-branch 'if' must be void" });
          return "void";
        }
        if (op === "while") {
          if (inC || a.length < 2) { errors.push({ code: "E_PARSE", fn: fn.name, message: "Invalid 'while'" }); return "void"; }
          const ct = checkExpr(a[0]);
          if (ct !== "bool") errors.push({ code: "E_TYPE", fn: fn.name, expected: "bool", actual: ct, message: "'while' cond must be bool" });
          scopes.push(new Map()); for (const b of a.slice(1)) checkExpr(b); scopes.pop();
          return "void";
        }
        if (op === "for") {
          if (inC || a.length < 2 || !Array.isArray(a[0]) || (a[0].length !== 3 && a[0].length !== 4) || a[0][0].k !== "sym") {
            errors.push({ code: "E_PARSE", fn: fn.name, message: "Expected (for (<var> <start> <end> [step]) <body...>)" }); return "void";
          }
          const vn = a[0][0].v;
          if (!IDENT_RE.test(vn) || RESERVED.has(vn)) errors.push({ code: "E_NAME", fn: fn.name, node: vn, message: `Invalid loop var '${vn}'` });
          for (const bnd of a[0].slice(1)) { const bt = checkExpr(bnd); if (bt !== "i64") errors.push({ code: "E_TYPE", fn: fn.name, expected: "i64", actual: bt, message: "'for' bounds must be i64" }); }
          scopes.push(new Map([[vn, { type: "i64", mut: false }]]));
          for (const b of a.slice(1)) checkExpr(b);
          scopes.pop();
          return "void";
        }
        if (op === "do") { scopes.push(new Map()); let lt = "void"; for (const b of a) lt = checkExpr(b, inC, allowRes); scopes.pop(); return lt; }
        if (op === "ret") {
          if (inC) { errors.push({ code: "E_CONTRACT", fn: fn.name, message: "'ret' forbidden in contracts" }); return "void"; }
          if (fn.retType === "void") { if (a.length) errors.push({ code: "E_TYPE", fn: fn.name, message: "Void fn cannot return value" }); return "void"; }
          if (a.length !== 1) { errors.push({ code: "E_ARITY", fn: fn.name, message: `Expected return value of type ${fn.retType}` }); return "void"; }
          const rt = checkExpr(a[0]);
          if (rt !== fn.retType) errors.push({ code: "E_TYPE", fn: fn.name, expected: fn.retType, actual: rt, message: "Return type mismatch" });
          return "void";
        }
        if (op === "new_u8" || op === "new_f64") {
          reqEff("alloc", e, inC);
          if (a.length !== 1) errors.push({ code: "E_ARITY", fn: fn.name, message: `'${op}' expects length` });
          else { const lt = checkExpr(a[0]); if (lt !== "i64") errors.push({ code: "E_TYPE", fn: fn.name, expected: "i64", actual: lt, message: `'${op}' length must be i64` }); }
          return op === "new_u8" ? "buf_u8" : "buf_f64";
        }
        if (op === "free") {
          reqEff("alloc", e, inC);
          if (a.length !== 1) errors.push({ code: "E_ARITY", fn: fn.name, message: "'free' expects 1 arg" });
          else { const bt = checkExpr(a[0]); if (bt !== "buf_u8" && bt !== "buf_f64") errors.push({ code: "E_TYPE", fn: fn.name, expected: "buf_u8|buf_f64", actual: bt, message: "'free' expects buffer" }); }
          return "void";
        }
        if (op === "get") {
          if (a.length !== 2) { errors.push({ code: "E_ARITY", fn: fn.name, message: "'get' expects 2 args" }); return "u8"; }
          const bt = checkExpr(a[0], inC, allowRes), it = checkExpr(a[1], inC, allowRes);
          if (it !== "i64") errors.push({ code: "E_TYPE", fn: fn.name, expected: "i64", actual: it, message: "'get' index must be i64" });
          if (bt === "buf_u8") return "u8";
          if (bt === "buf_f64") return "f64";
          errors.push({ code: "E_TYPE", fn: fn.name, expected: "buf_u8|buf_f64", actual: bt, message: "'get' expects buffer" }); return "u8";
        }
        if (op === "put") {
          reqEff("write", e, inC);
          if (a.length !== 3) { errors.push({ code: "E_ARITY", fn: fn.name, message: "'put' expects 3 args" }); return "void"; }
          const bt = checkExpr(a[0]), it = checkExpr(a[1]), vt = checkExpr(a[2]);
          if (it !== "i64") errors.push({ code: "E_TYPE", fn: fn.name, expected: "i64", actual: it, message: "'put' index must be i64" });
          if (bt === "buf_u8" && vt !== "u8") errors.push({ code: "E_TYPE", fn: fn.name, expected: "u8", actual: vt, message: "'put' on buf_u8 requires u8" });
          else if (bt === "buf_f64" && vt !== "f64") errors.push({ code: "E_TYPE", fn: fn.name, expected: "f64", actual: vt, message: "'put' on buf_f64 requires f64" });
          else if (bt !== "buf_u8" && bt !== "buf_f64") errors.push({ code: "E_TYPE", fn: fn.name, expected: "buf_u8|buf_f64", actual: bt, message: "'put' expects buffer" });
          return "void";
        }
        if (op === "print_i64" || op === "print_f64") {
          reqEff("io", e, inC);
          const exp = op === "print_i64" ? "i64" : "f64";
          if (a.length !== 1) errors.push({ code: "E_ARITY", fn: fn.name, message: `'${op}' expects 1 arg` });
          else { const at = checkExpr(a[0]); if (at !== exp) errors.push({ code: "E_TYPE", fn: fn.name, expected: exp, actual: at, message: `'${op}' expects ${exp}` }); }
          return "void";
        }
        const callee = mod.fnMap.get(op);
        if (!callee) { errors.push({ code: "E_UNDEF", fn: fn.name, node: toCanon(e), message: `Unknown function or operator '${op}'` }); return "i64"; }
        for (const ef of callee.effects) reqEff(ef, e, inC);
        if (a.length !== callee.params.length) { errors.push({ code: "E_ARITY", fn: fn.name, message: `'${op}' expects ${callee.params.length} args` }); return callee.retType; }
        for (let i = 0; i < a.length; i++) {
          const at = checkExpr(a[i], inC, allowRes);
          if (at !== callee.params[i][1]) errors.push({ code: "E_TYPE", fn: fn.name, node: toCanon(a[i]), expected: callee.params[i][1], actual: at, message: `Arg mismatch calling '${op}'` });
        }
        return callee.retType;
      }

      for (const p of fn.pres) { const pt = checkExpr(p, true, false); if (pt !== "bool") errors.push({ code: "E_CONTRACT", fn: fn.name, expected: "bool", actual: pt, message: "pre must be bool" }); }
      for (const p of fn.posts) { const pt = checkExpr(p, true, true); if (pt !== "bool") errors.push({ code: "E_CONTRACT", fn: fn.name, expected: "bool", actual: pt, message: "post must be bool" }); }
      let lastT = "void", didRet = false;
      for (const b of fn.body) { lastT = checkExpr(b); if (alwaysReturns(b)) didRet = true; }
      if (fn.retType !== "void" && !didRet && lastT !== fn.retType) {
        errors.push({ code: "E_TYPE", fn: fn.name, expected: fn.retType, actual: lastT, message: `Function '${fn.name}' must return ${fn.retType}` });
      }
    }
    if (errors.length) throw { diagnostics: errors };
  }

  async function sha256Hex(bytes) {
    const buf = typeof bytes === "string" ? new TextEncoder().encode(bytes) : bytes;
    const hash = await crypto.subtle.digest("SHA-256", buf);
    return Array.from(new Uint8Array(hash)).map(b => b.toString(16).padStart(2, "0")).join("");
  }

  function normalizeFn(fn, fnHashes, allNames, sccSlots) {
    let counter = 0;
    const env = [new Map()];
    const bind = (n) => { const s = `$${counter++}`; env[env.length - 1].set(n, s); return s; };
    const lookup = (n) => { for (let i = env.length - 1; i >= 0; i--) if (env[i].has(n)) return env[i].get(n); return null; };
    const pStr = fn.params.map(([p, t]) => `(${bind(p)} ${t})`).join(" ");
    function norm(e, allowRes = false) {
      if (!Array.isArray(e)) {
        if (e.k !== "sym") return toCanon(e);
        if (allowRes && e.v === "res") return "$res";
        return lookup(e.v) || e.v;
      }
      if (!e.length) return "()";
      const op = e[0].v;
      if (op === "let" || op === "mut") {
        if (e.length === 3) { const r = norm(e[2], allowRes); return `(${op} ${bind(e[1].v)} ${r})`; }
        if (e.length === 4) { const r = norm(e[3], allowRes); return `(${op} ${bind(e[1].v)} ${e[2].v} ${r})`; }
      }
      if (op === "if") {
        const c = norm(e[1], allowRes);
        env.push(new Map()); const t = norm(e[2], allowRes); env.pop();
        if (e.length === 4) { env.push(new Map()); const f = norm(e[3], allowRes); env.pop(); return `(if ${c} ${t} ${f})`; }
        return `(if ${c} ${t})`;
      }
      if (op === "while") {
        const c = norm(e[1], allowRes);
        env.push(new Map()); const b = e.slice(2).map(x => norm(x, allowRes)).join(" "); env.pop();
        return `(while ${c} ${b})`;
      }
      if (op === "for") {
        const h = e[1];
        const s = norm(h[1], allowRes), en = norm(h[2], allowRes), st = h.length === 4 ? " " + norm(h[3], allowRes) : "";
        env.push(new Map()); const sl = bind(h[0].v); const b = e.slice(2).map(x => norm(x, allowRes)).join(" "); env.pop();
        return `(for (${sl} ${s} ${en}${st}) ${b})`;
      }
      if (op === "do") { env.push(new Map()); const b = e.slice(1).map(x => norm(x, allowRes)).join(" "); env.pop(); return `(do ${b})`; }
      if (allNames.has(op)) {
        const cal = (sccSlots && sccSlots.has(op)) ? sccSlots.get(op) : (op === fn.name ? "#self" : `#${fnHashes.get(op)}`);
        const args = e.slice(1).map(x => norm(x, allowRes)).join(" ");
        return args ? `(${cal} ${args})` : `(${cal})`;
      }
      const args = e.slice(1).map(x => norm(x, allowRes)).join(" ");
      return args ? `(${op} ${args})` : `(${op})`;
    }
    const pres = fn.pres.map(p => `(pre ${norm(p)})`);
    const posts = fn.posts.map(p => `(post ${norm(p, true)})`);
    const body = fn.body.map(b => norm(b));
    return [`(fn (${pStr}) ${fn.retType} (${fn.effects.join(" ")})`, ...pres, ...posts, ...body].join(" ") + ")";
  }

  function tarjanSccs(nodes, deps) {
    let idx = 0;
    const stack = [], onStack = new Set(), indices = new Map(), low = new Map(), sccs = [];
    function sc(v) {
      indices.set(v, idx); low.set(v, idx); idx++;
      stack.push(v); onStack.add(v);
      for (const w of [...deps.get(v)].sort()) {
        if (!indices.has(w)) { sc(w); low.set(v, Math.min(low.get(v), low.get(w))); }
        else if (onStack.has(w)) low.set(v, Math.min(low.get(v), indices.get(w)));
      }
      if (low.get(v) === indices.get(v)) {
        const comp = [];
        while (true) { const w = stack.pop(); onStack.delete(w); comp.push(w); if (w === v) break; }
        sccs.push(comp.sort());
      }
    }
    for (const n of [...nodes].sort()) if (!indices.has(n)) sc(n);
    return sccs;
  }

  function cmpCodepoint(a, b) { return a < b ? -1 : (a > b ? 1 : 0); }

  async function computeHashes(mod) {
    const allNames = new Set(mod.fns.map(f => f.name));
    const deps = new Map(mod.fns.map(f => [f.name, new Set()]));
    function scan(e, s) {
      if (Array.isArray(e) && e.length) {
        if (e[0].k === "sym") {
          const op = e[0].v;
          if (op === "for" && e.length >= 2 && Array.isArray(e[1])) {
            for (const x of e[1].slice(1)) scan(x, s);
            for (const x of e.slice(2)) scan(x, s);
            return;
          }
          if (op === "let" || op === "mut" || op === "set") {
            scan(e[e.length - 1], s);
            return;
          }
          if (allNames.has(op)) s.add(op);
        }
        for (const x of e.slice(1)) scan(x, s);
      }
    }
    for (const fn of mod.fns) {
      for (const e of [...fn.pres, ...fn.posts, ...fn.body]) scan(e, deps.get(fn.name));
      deps.get(fn.name).delete(fn.name);
    }
    const fnHashes = new Map();
    for (const comp of tarjanSccs([...allNames], deps)) {
      if (comp.length === 1) {
        const n = comp[0], fn = mod.fnMap.get(n);
        const h = await sha256Hex(normalizeFn(fn, fnHashes, allNames, null));
        fn.hash = h; fnHashes.set(n, h);
      } else {
        const preSlots = new Map(comp.map(m => [m, "#cycle"]));
        const keyed = await Promise.all(comp.map(async m => [await sha256Hex(normalizeFn(mod.fnMap.get(m), fnHashes, allNames, preSlots)), m]));
        keyed.sort((a, b) => cmpCodepoint(a[0], b[0]) || cmpCodepoint(a[1], b[1]));
        const ordered = keyed.map(x => x[1]);
        const sccSlots = new Map(ordered.map((m, i) => [m, `#scc${i}`]));
        const cycleNorm = "(scc " + ordered.map(m => normalizeFn(mod.fnMap.get(m), fnHashes, allNames, sccSlots)).join(" ") + ")";
        const cycleHash = await sha256Hex(cycleNorm);
        for (let i = 0; i < ordered.length; i++) {
          const h = await sha256Hex(`${cycleHash}:${i}`);
          mod.fnMap.get(ordered[i]).hash = h; fnHashes.set(ordered[i], h);
        }
      }
    }
    const merkleInput = [...mod.fns].sort((a, b) => cmpCodepoint(a.name, b.name)).map(f => `${f.name}:${f.hash}`).join("\n");
    mod.merkleRoot = await sha256Hex(merkleInput);
  }

  // ---------- WebAssembly Binary Emitter ----------
  const WTYPE = { i64: 0x7e, f64: 0x7c, u8: 0x7f, bool: 0x7f, buf_u8: 0x7f, buf_f64: 0x7f };
  const WNAME = { 0x7f: "i32", 0x7e: "i64", 0x7c: "f64" };
  function uleb(v) { const out = []; let x = v >>> 0; do { let b = x & 0x7f; x >>>= 7; if (x) b |= 0x80; out.push(b); } while (x); return out; }
  function sleb64(big) { const out = []; let v = BigInt(big); while (true) { const b = Number(v & 0x7fn); v >>= 7n; const done = (v === 0n && (b & 0x40) === 0) || (v === -1n && (b & 0x40) !== 0); out.push(done ? b : (b | 0x80)); if (done) break; } return out; }
  function sleb32(v) { const out = []; let x = v | 0; while (true) { const b = x & 0x7f; x >>= 7; const done = (x === 0 && (b & 0x40) === 0) || (x === -1 && (b & 0x40) !== 0); out.push(done ? b : (b | 0x80)); if (done) break; } return out; }
  function f64Bytes(val) { const buf = new ArrayBuffer(8); new DataView(buf).setFloat64(0, val, true); return Array.from(new Uint8Array(buf)); }
  function strBytes(s) { const b = Array.from(new TextEncoder().encode(s)); return [...uleb(b.length), ...b]; }
  function section(id, payload) { return [id, ...uleb(payload.length), ...payload]; }
  function customSection(name, rawBytes) { return section(0x00, [...strBytes(name), ...Array.from(rawBytes)]); }

  function compileToWasm(mod, tier) {
    const types = [], typeKeyMap = new Map();
    function internType(params, results) {
      const key = `${params.join(",")}=>${results.join(",")}`;
      if (typeKeyMap.has(key)) return typeKeyMap.get(key);
      const id = types.length;
      types.push([0x60, ...uleb(params.length), ...params, ...uleb(results.length), ...results]);
      typeKeyMap.set(key, id);
      return id;
    }
    const tPrintI64 = internType([0x7e], []);
    const tPrintF64 = internType([0x7c], []);
    const tTrap = internType([0x7f], []);
    const tAlloc = internType([0x7e, 0x7f], [0x7f]);
    const IMPORT_COUNT = 4;

    const fnIndex = new Map(), fnTypeIds = [];
    mod.fns.forEach((fn, i) => {
      fnIndex.set(fn.name, IMPORT_COUNT + i);
      fnTypeIds.push(internType(fn.params.map(([, t]) => WTYPE[t]), fn.retType === "void" ? [] : [WTYPE[fn.retType]]));
    });

    const contractMessages = [], watLines = [], bodies = [];
    for (const fn of mod.fns) {
      const locals = [], paramCount = fn.params.length;
      const scopes = [new Map()], paramScope = new Map();
      fn.params.forEach(([p, t], idx) => { const e = { idx, ktype: t }; scopes[0].set(p, e); paramScope.set(p, e); });
      const allocLocal = (wt) => { const i = paramCount + locals.length; locals.push(wt); return i; };
      const lookup = (v, paramsOnly) => {
        if (paramsOnly) return paramScope.get(v);
        for (let i = scopes.length - 1; i >= 0; i--) if (scopes[i].has(v)) return scopes[i].get(v);
        throw new Error(`Missing local ${v}`);
      };

      const code = [];
      const watFn = [`(func $${fn.name} ${fn.params.map(([p, t]) => `(param $${p} ${WNAME[WTYPE[t]]})`).join(" ")}${fn.retType === "void" ? "" : ` (result ${WNAME[WTYPE[fn.retType]]})`}`];
      let resLocal = null;
      const emit = (bytes, wt) => { for (const b of bytes) code.push(b); if (wt) watFn.push("  " + wt); };

      function emitContract(expr, kind) {
        if (tier === "release") return;
        const msgId = contractMessages.length;
        contractMessages.push({ fn: fn.name, kind, expr: toCanon(expr) });
        emitExpr(expr, true);
        emit([0x45, 0x04, 0x40, 0x41, ...sleb32(msgId), 0x10, ...uleb(2), 0x00, 0x0b], `i32.eqz; if (call $env.trap ${msgId}; unreachable) end`);
      }

      function emitReturnWithPosts(expr) {
        if (fn.retType === "void") {
          for (const post of fn.posts) emitContract(post, "post");
          emit([0x0f], "return");
          return;
        }
        emitExpr(expr, false);
        if (fn.posts.length && tier !== "release") {
          if (resLocal === null) resLocal = allocLocal(WTYPE[fn.retType]);
          emit([0x21, ...uleb(resLocal)], "local.set $res");
          for (const post of fn.posts) emitContract(post, "post");
          emit([0x20, ...uleb(resLocal)], "local.get $res");
        }
        emit([0x0f], "return");
      }

      function emitExpr(e, inC = false) {
        if (!Array.isArray(e)) {
          if (e.k === "int") { emit([0x42, ...sleb64(e.v)], `i64.const ${e.v}`); return "i64"; }
          if (e.k === "float") { emit([0x44, ...f64Bytes(e.v)], `f64.const ${formatFloat(e.v)}`); return "f64"; }
          if (e.k === "bool") { emit([0x41, ...sleb32(e.v ? 1 : 0)], `i32.const ${e.v ? 1 : 0}`); return "bool"; }
          if (e.v === "res" && resLocal !== null) { emit([0x20, ...uleb(resLocal)], "local.get $res"); return fn.retType; }
          const loc = lookup(e.v, inC);
          emit([0x20, ...uleb(loc.idx)], `local.get $${e.v}`);
          return loc.ktype;
        }
        const op = e[0].v, a = e.slice(1);
        if (op === "let" || op === "mut") {
          const rhs = a.length === 3 ? a[2] : a[1];
          const kt = emitExpr(rhs);
          if (kt === "never") return "never";
          const idx = allocLocal(WTYPE[kt]);
          scopes[scopes.length - 1].set(a[0].v, { idx, ktype: kt });
          emit([0x21, ...uleb(idx)], `local.set $${a[0].v}`);
          return "void";
        }
        if (op === "set") {
          const vt = emitExpr(a[1]);
          if (vt === "never") return "never";
          emit([0x21, ...uleb(lookup(a[0].v, false).idx)], `local.set $${a[0].v}`);
          return "void";
        }
        if (BIN_ARITH.has(op)) {
          const t = emitExpr(a[0], inC);
          if (t === "never") return "never";
          const t2 = emitExpr(a[1], inC);
          if (t2 === "never") return "never";
          if (t === "i64") {
            const m = { "+": [0x7c, "i64.add"], "-": [0x7d, "i64.sub"], "*": [0x7e, "i64.mul"], "/": [0x7f, "i64.div_s"], "%": [0x81, "i64.rem_s"] };
            emit([m[op][0]], m[op][1]);
          } else {
            const m = { "+": [0xa0, "f64.add"], "-": [0xa1, "f64.sub"], "*": [0xa2, "f64.mul"], "/": [0xa3, "f64.div"] };
            emit([m[op][0]], m[op][1]);
          }
          return t;
        }
        if (BIN_CMP.has(op)) {
          const t = emitExpr(a[0], inC);
          if (t === "never") return "never";
          const t2 = emitExpr(a[1], inC);
          if (t2 === "never") return "never";
          if (t === "i64") {
            const m = { "==": [0x51, "i64.eq"], "!=": [0x52, "i64.ne"], "<": [0x53, "i64.lt_s"], ">": [0x55, "i64.gt_s"], "<=": [0x57, "i64.le_s"], ">=": [0x59, "i64.ge_s"] };
            emit([m[op][0]], m[op][1]);
          } else if (t === "f64") {
            const m = { "==": [0x61, "f64.eq"], "!=": [0x62, "f64.ne"], "<": [0x63, "f64.lt"], ">": [0x64, "f64.gt"], "<=": [0x65, "f64.le"], ">=": [0x66, "f64.ge"] };
            emit([m[op][0]], m[op][1]);
          } else {
            const m = { "==": [0x46, "i32.eq"], "!=": [0x47, "i32.ne"], "<": [0x49, "i32.lt_u"], ">": [0x4b, "i32.gt_u"], "<=": [0x4d, "i32.le_u"], ">=": [0x4f, "i32.ge_u"] };
            emit([m[op][0]], m[op][1]);
          }
          return "bool";
        }
        if (op === "&&") {
          if (emitExpr(a[0], inC) === "never") return "never";
          emit([0x04, 0x7f], "if (result i32)"); emitExpr(a[1], inC); emit([0x05, 0x41, 0x00, 0x0b], "else i32.const 0 end"); return "bool";
        }
        if (op === "||") {
          if (emitExpr(a[0], inC) === "never") return "never";
          emit([0x04, 0x7f, 0x41, 0x01, 0x05], "if (result i32) i32.const 1 else"); emitExpr(a[1], inC); emit([0x0b], "end"); return "bool";
        }
        if (UNARY_OPS.has(op)) {
          if (op === "neg") {
            const t = fn.exprTypes.get(a[0]);
            if (t === "i64") { emit([0x42, 0x00], "i64.const 0"); if (emitExpr(a[0], inC) === "never") return "never"; emit([0x7d], "i64.sub"); return "i64"; }
            if (emitExpr(a[0], inC) === "never") return "never"; emit([0x9a], "f64.neg"); return "f64";
          }
          if (emitExpr(a[0], inC) === "never") return "never";
          if (op === "!") { emit([0x45], "i32.eqz"); return "bool"; }
          if (op === "i2f") { emit([0xb9], "f64.convert_i64_s"); return "f64"; }
          if (op === "f2i") { emit([0xb0], "i64.trunc_f64_s"); return "i64"; }
          if (op === "i2u8") { emit([0xa7, 0x41, ...sleb32(0xff), 0x71], "i32.wrap_i64; i32.and 255"); return "u8"; }
          if (op === "u82i") { emit([0xad], "i64.extend_i32_u"); return "i64"; }
        }
        if (op === "if") {
          if (emitExpr(a[0], inC) === "never") return "never";
          const et = fn.exprTypes.get(e) || "void";
          const bt = et === "void" ? 0x40 : WTYPE[et];
          emit([0x04, bt], et === "void" ? "if" : `if (result ${WNAME[bt]})`);
          scopes.push(new Map());
          const tt = emitExpr(a[1], inC);
          if (et === "void" && tt !== "void" && tt !== "never") emit([0x1a], "drop");
          scopes.pop();
          let ft = "void";
          if (a.length === 3) {
            emit([0x05], "else");
            scopes.push(new Map());
            ft = emitExpr(a[2], inC);
            if (et === "void" && ft !== "void" && ft !== "never") emit([0x1a], "drop");
            scopes.pop();
          }
          emit([0x0b], "end");
          if (a.length === 3 && (tt === "never" || alwaysReturns(a[1])) && (ft === "never" || alwaysReturns(a[2]))) {
            emit([0x00], "unreachable");
            return "never";
          }
          return et;
        }
        if (op === "while") {
          emit([0x02, 0x40, 0x03, 0x40], "block $brk (loop $cnt");
          const ct = emitExpr(a[0]);
          if (ct !== "never") emit([0x45, 0x0d, 0x01], "i32.eqz; br_if $brk");
          scopes.push(new Map());
          for (const b of a.slice(1)) { const bt = emitExpr(b); if (bt === "never") break; if (bt !== "void") emit([0x1a], "drop"); }
          scopes.pop();
          emit([0x0c, 0x00, 0x0b, 0x0b], "br $cnt))");
          return "void";
        }
        if (op === "for") {
          const hdr = a[0], vname = hdr[0].v;
          const iLoc = allocLocal(0x7e), endLoc = allocLocal(0x7e), stepLoc = allocLocal(0x7e);
          if (emitExpr(hdr[1]) === "never") return "never"; emit([0x21, ...uleb(iLoc)], `local.set $${vname}`);
          if (emitExpr(hdr[2]) === "never") return "never"; emit([0x21, ...uleb(endLoc)], "local.set $end");
          if (hdr.length === 4) { if (emitExpr(hdr[3]) === "never") return "never"; } else emit([0x42, 0x01], "i64.const 1");
          emit([0x21, ...uleb(stepLoc)], "local.set $step");
          emit([0x02, 0x40, 0x03, 0x40], "block $fbrk (loop $fcnt");
          // Support positive, negative, and zero step safely
          emit([
            0x20, ...uleb(stepLoc), 0x42, 0x00, 0x55, // step > 0
            0x20, ...uleb(iLoc), 0x20, ...uleb(endLoc), 0x53, // i < end
            0x71, // and
            0x20, ...uleb(stepLoc), 0x42, 0x00, 0x53, // step < 0
            0x20, ...uleb(iLoc), 0x20, ...uleb(endLoc), 0x55, // i > end
            0x71, // and
            0x72, // or
            0x45, 0x0d, 0x01, // eqz; br_if $fbrk
          ], `br_if $fbrk (loop_done $${vname} $end $step)`);
          scopes.push(new Map([[vname, { idx: iLoc, ktype: "i64" }]]));
          for (const b of a.slice(1)) { const bt = emitExpr(b); if (bt === "never" || alwaysReturns(b)) break; if (bt !== "void") emit([0x1a], "drop"); }
          scopes.pop();
          // Overflow-safe signed step update: exit loop if cur + step would overflow i64
          emit([
            0x20, ...uleb(stepLoc), 0x42, 0x00, 0x55, // step > 0
            0x20, ...uleb(iLoc), 0x42, ...sleb64(9223372036854775807n), 0x20, ...uleb(stepLoc), 0x7d, 0x55, // cur > MAX - step
            0x71,
            0x20, ...uleb(stepLoc), 0x42, 0x00, 0x53, // step < 0
            0x20, ...uleb(iLoc), 0x42, ...sleb64(-9223372036854775808n), 0x20, ...uleb(stepLoc), 0x7d, 0x53, // cur < MIN - step
            0x71,
            0x72, 0x0d, 0x01, // br_if $fbrk on overflow
            0x20, ...uleb(iLoc), 0x20, ...uleb(stepLoc), 0x7c, 0x21, ...uleb(iLoc), 0x0c, 0x00, 0x0b, 0x0b,
          ], `overflow_safe_step $${vname} $step; br $fcnt))`);
          return "void";
        }
        if (op === "do") {
          scopes.push(new Map());
          let lt = "void";
          for (let i = 0; i < a.length; i++) {
            lt = emitExpr(a[i], inC);
            if (lt === "never" || alwaysReturns(a[i])) { lt = "never"; break; }
            if (i < a.length - 1 && lt !== "void") emit([0x1a], "drop");
          }
          scopes.pop();
          return lt;
        }
        if (op === "ret") { emitReturnWithPosts(a[0]); return "never"; }
        if (op === "new_u8" || op === "new_f64") {
          if (emitExpr(a[0]) === "never") return "never";
          const esz = op === "new_u8" ? 1 : 8;
          emit([0x41, ...sleb32(esz), 0x10, ...uleb(3)], `i32.const ${esz}; call $env.alloc`);
          return op === "new_u8" ? "buf_u8" : "buf_f64";
        }
        if (op === "free") { if (emitExpr(a[0]) === "never") return "never"; emit([0x1a], "drop ;; bump-arena free"); return "void"; }
        if (op === "get") {
          const bt = emitExpr(a[0], inC); if (bt === "never") return "never";
          if (emitExpr(a[1], inC) === "never") return "never"; emit([0xa7], "i32.wrap_i64");
          if (bt === "buf_u8") { emit([0x6a, 0x2d, 0x00, 0x00], "i32.add; i32.load8_u"); return "u8"; }
          emit([0x41, 0x03, 0x74, 0x6a, 0x2b, 0x03, 0x00], "i32.shl 3; i32.add; f64.load"); return "f64";
        }
        if (op === "put") {
          const bt = emitExpr(a[0]); if (bt === "never") return "never";
          if (emitExpr(a[1]) === "never") return "never"; emit([0xa7], "i32.wrap_i64");
          if (bt === "buf_u8") { emit([0x6a], "i32.add"); if (emitExpr(a[2]) === "never") return "never"; emit([0x3a, 0x00, 0x00], "i32.store8"); }
          else { emit([0x41, 0x03, 0x74, 0x6a], "i32.shl 3; i32.add"); if (emitExpr(a[2]) === "never") return "never"; emit([0x39, 0x03, 0x00], "f64.store"); }
          return "void";
        }
        if (op === "print_i64") { if (emitExpr(a[0]) === "never") return "never"; emit([0x10, ...uleb(0)], "call $env.print_i64"); return "void"; }
        if (op === "print_f64") { if (emitExpr(a[0]) === "never") return "never"; emit([0x10, ...uleb(1)], "call $env.print_f64"); return "void"; }
        const callee = mod.fnMap.get(op);
        for (const arg of a) { if (emitExpr(arg, inC) === "never") return "never"; }
        emit([0x10, ...uleb(fnIndex.get(op))], `call $${op}`);
        return callee.retType;
      }

      for (const pre of fn.pres) emitContract(pre, "pre");
      let endedWithRet = false;
      for (let i = 0; i < fn.body.length; i++) {
        const isLast = i === fn.body.length - 1;
        const stmt = fn.body[i];
        if (endedWithRet) break;
        if (isLast && fn.retType !== "void" && !alwaysReturns(stmt)) {
          const lt = emitExpr(stmt);
          if (lt === "never") { endedWithRet = true; break; }
          if (fn.posts.length && tier !== "release") {
            if (resLocal === null) resLocal = allocLocal(WTYPE[fn.retType]);
            emit([0x21, ...uleb(resLocal)], "local.set $res");
            for (const post of fn.posts) emitContract(post, "post");
            emit([0x20, ...uleb(resLocal)], "local.get $res");
          }
        } else {
          const st = emitExpr(stmt);
          if (st === "never" || alwaysReturns(stmt)) {
            endedWithRet = true;
            break;
          }
          if (st !== "void") emit([0x1a], "drop");
          if (isLast && fn.retType === "void" && fn.posts.length && tier !== "release") {
            for (const post of fn.posts) emitContract(post, "post");
          }
        }
      }
      if (endedWithRet && fn.retType !== "void") emit([0x00], "unreachable");
      code.push(0x0b);
      watFn.push(")");
      watLines.push(watFn.join("\n"));

      const locDecls = locals.map(t => [1, t]);
      const bodyPayload = [...uleb(locDecls.length), ...locDecls.flat(), ...code];
      bodies.push([...uleb(bodyPayload.length), ...bodyPayload]);
    }

    const typeSec = section(0x01, [...uleb(types.length), ...types.flat()]);
    const imports = [
      [...strBytes("env"), ...strBytes("print_i64"), 0x00, ...uleb(tPrintI64)],
      [...strBytes("env"), ...strBytes("print_f64"), 0x00, ...uleb(tPrintF64)],
      [...strBytes("env"), ...strBytes("trap"), 0x00, ...uleb(tTrap)],
      [...strBytes("env"), ...strBytes("alloc"), 0x00, ...uleb(tAlloc)],
      [...strBytes("env"), ...strBytes("mem"), 0x02, 0x00, ...uleb(16)],
    ];
    const importSec = section(0x02, [...uleb(imports.length), ...imports.flat()]);
    const funcSec = section(0x03, [...uleb(fnTypeIds.length), ...fnTypeIds.flatMap(uleb)]);
    const exports = mod.fns.map(fn => [...strBytes(fn.name), 0x00, ...uleb(fnIndex.get(fn.name))]);
    const exportSec = section(0x07, [...uleb(exports.length), ...exports.flat()]);
    const codeSec = section(0x0a, [...uleb(bodies.length), ...bodies.flat()]);
    const cleanWasm = new Uint8Array([0x00, 0x61, 0x73, 0x6d, 0x01, 0x00, 0x00, 0x00, ...typeSec, ...importSec, ...funcSec, ...exportSec, ...codeSec]);
    return { cleanWasm, contractMessages, wat: watLines.join("\n\n") };
  }

  async function compressBytes(raw) {
    if (typeof CompressionStream !== "undefined") {
      const cs = new CompressionStream("deflate-raw");
      const w = cs.writable.getWriter(); w.write(raw); w.close();
      return { alg: "deflate-raw", bytes: new Uint8Array(await new Response(cs.readable).arrayBuffer()) };
    }
    return { alg: "raw", bytes: raw };
  }
  async function decompressBytes(bytes, alg) {
    if (alg === "deflate-raw" && typeof DecompressionStream !== "undefined") {
      const ds = new DecompressionStream("deflate-raw");
      const w = ds.writable.getWriter(); w.write(bytes); w.close();
      return new Uint8Array(await new Response(ds.readable).arrayBuffer());
    }
    return bytes;
  }

  function parseWasmSections(bytes) {
    let pos = 8;
    const secs = [];
    const SEC_NAMES = { 0: "custom", 1: "type", 2: "import", 3: "function", 5: "memory", 7: "export", 10: "code" };
    function readUleb() { let res = 0, sh = 0; while (true) { const b = bytes[pos++]; res |= (b & 0x7f) << sh; if ((b & 0x80) === 0) break; sh += 7; } return res; }
    while (pos < bytes.length) {
      const start = pos, id = bytes[pos++], size = readUleb(), payload = bytes.slice(pos, pos + size);
      pos += size;
      let name = SEC_NAMES[id] || `sec_${id}`, customData = payload;
      if (id === 0) {
        let p = 0, nlen = 0, sh = 0;
        while (true) { const b = payload[p++]; nlen |= (b & 0x7f) << sh; if ((b & 0x80) === 0) break; sh += 7; }
        name = new TextDecoder().decode(payload.slice(p, p + nlen));
        customData = payload.slice(p + nlen);
      }
      secs.push({ id, name, runtimeLoaded: id !== 0, offset: start, totalBytes: pos - start, payloadBytes: size, data: customData, rawSection: bytes.slice(start, pos) });
    }
    return secs;
  }

  function projectExpr(e, ind = 0) {
    const pad = "  ".repeat(ind);
    if (!Array.isArray(e)) return toCanon(e);
    const op = e[0].v, a = e.slice(1);
    if (op === "let" || op === "mut") {
      const kw = op === "let" ? "let" : "let mut";
      return a.length === 3 ? `${kw} ${a[0].v}: ${a[1].v} = ${projectExpr(a[2])}` : `${kw} ${a[0].v} = ${projectExpr(a[1])}`;
    }
    if (op === "set") return `${a[0].v} = ${projectExpr(a[1])}`;
    if (BIN_ARITH.has(op) || BIN_CMP.has(op) || BIN_LOGIC.has(op)) return `(${projectExpr(a[0])} ${op} ${projectExpr(a[1])})`;
    if (op === "!") return `!${projectExpr(a[0])}`;
    if (op === "neg") return `-${projectExpr(a[0])}`;
    if (op === "get") return `${projectExpr(a[0])}[${projectExpr(a[1])}]`;
    if (op === "put") return `${projectExpr(a[0])}[${projectExpr(a[1])}] = ${projectExpr(a[2])}`;
    if (op === "ret") return a.length ? `return ${projectExpr(a[0])}` : "return";
    if (op === "if") {
      if (a.length === 2) return `if ${projectExpr(a[0])} {\n${pad}  ${projectExpr(a[1], ind + 1)}\n${pad}}`;
      return `if ${projectExpr(a[0])} {\n${pad}  ${projectExpr(a[1], ind + 1)}\n${pad}} else {\n${pad}  ${projectExpr(a[2], ind + 1)}\n${pad}}`;
    }
    if (op === "while") return `while ${projectExpr(a[0])} {\n${a.slice(1).map(b => `${pad}  ${projectExpr(b, ind + 1)}`).join("\n")}\n${pad}}`;
    if (op === "for") {
      const h = a[0], st = h.length === 4 ? ` step ${projectExpr(h[3])}` : "";
      return `for ${h[0].v} in ${projectExpr(h[1])}..${projectExpr(h[2])}${st} {\n${a.slice(1).map(b => `${pad}  ${projectExpr(b, ind + 1)}`).join("\n")}\n${pad}}`;
    }
    if (op === "do") return a.map(b => `${pad}${projectExpr(b, ind)}`).join("\n").trimStart();
    return `${op}(${a.map(x => projectExpr(x)).join(", ")})`;
  }

  function projectFn(fn) {
    const ps = fn.params.map(([p, t]) => `${p}: ${t}`).join(", ");
    const ef = fn.effects.length ? fn.effects.join("+") : "pure";
    const lines = [`fn ${fn.name}(${ps}) -> ${fn.retType}  // #${fn.hash.slice(0, 12)} [${ef}]`];
    for (const p of fn.pres) lines.push(`  requires ${projectExpr(p)}`);
    for (const p of fn.posts) lines.push(`  ensures  ${projectExpr(p)}`);
    lines.push("{");
    for (const b of fn.body) lines.push(`  ${projectExpr(b, 1)}`);
    lines.push("}");
    return lines.join("\n");
  }

  async function buildAndRun(src, tier = "fast") {
    const t0 = performance.now();
    const mod = parseModule(src);
    checkModule(mod);
    await computeHashes(mod);
    const tCheck = performance.now();

    // Per-function compressed AST slices for true lazy unfold!
    const chunks = [];
    const fnEntries = [];
    let off = 0, rawTotal = 0, alg = "raw";
    for (const fn of mod.fns) {
      const raw = new TextEncoder().encode(toCanon(fn.raw));
      rawTotal += raw.length;
      const c = await compressBytes(raw);
      alg = c.alg;
      chunks.push(c.bytes);
      fnEntries.push({
        name: fn.name, hash: fn.hash, params: fn.params, ret: fn.retType, effects: fn.effects,
        pre: fn.pres.map(toCanon), post: fn.posts.map(toCanon),
        ast_offset: off, ast_len: c.bytes.length,
      });
      off += c.bytes.length;
    }
    const astBlob = new Uint8Array(off);
    let p = 0;
    for (const ch of chunks) { astBlob.set(ch, p); p += ch.length; }

    const { cleanWasm, contractMessages, wat } = compileToWasm(mod, tier);
    const cleanSha = await sha256Hex(cleanWasm);

    const idxObj = { format: "2.0-wasm", module: mod.name, merkle_root: mod.merkleRoot, order: mod.fns.map(f => f.name), functions: fnEntries };
    const idxBytes = new TextEncoder().encode(JSON.stringify(idxObj));
    const provObj = {
      format: "2.0-wasm", module: mod.name, merkle_root: mod.merkleRoot, clean_wasm_sha256: cleanSha,
      tier, ast_compression: alg, ast_raw_bytes: rawTotal, ast_compressed_bytes: astBlob.length,
      snapshot_uri: `karyon://merkle/${mod.merkleRoot}`,
    };
    const provBytes = new TextEncoder().encode(JSON.stringify(provObj));

    const packedWasm = new Uint8Array([
      ...cleanWasm,
      ...customSection("karyon.idx", idxBytes),
      ...customSection("karyon.ast", astBlob),
      ...customSection("karyon.prov", provBytes),
    ]);
    const tBuild = performance.now();

    const stdout = [];
    let trapError = null, runtimeError = null;
    const mem = new WebAssembly.Memory({ initial: 16, maximum: 512 });
    let heapPtr = 64;
    const imports = {
      env: {
        mem,
        print_i64(v) { stdout.push(v.toString()); },
        print_f64(v) { stdout.push(Object.is(v, -0) ? "-0.000000" : v.toFixed(6)); },
        trap(id) {
          const m = contractMessages[id];
          trapError = { contract_violation: `${m.kind}:${m.expr}`, fn: m.fn, exit_code: 101 };
          throw new Error("KARYON_CONTRACT_TRAP");
        },
        alloc(lenBig, elemSize) {
          const bytes = Number(lenBig) * elemSize;
          if (bytes < 0 || bytes > 32 * 1024 * 1024) throw new Error("Allocation exceeds 32 MB browser sandbox limit");
          heapPtr = (heapPtr + 7) & ~7;
          const ptr = heapPtr, needed = ptr + bytes;
          if (needed > mem.buffer.byteLength) mem.grow(Math.ceil((needed - mem.buffer.byteLength) / 65536));
          new Uint8Array(mem.buffer, ptr, bytes).fill(0);
          heapPtr = needed;
          return ptr;
        },
      },
    };

    const { instance } = await WebAssembly.instantiate(packedWasm, imports);
    const tRun0 = performance.now();
    let exitCode = "0";
    let posixExitCode = 0;
    if (typeof instance.exports.main === "function") {
      try {
        const ret = instance.exports.main();
        if (typeof ret === "bigint") {
          exitCode = ret.toString();
          posixExitCode = Number(BigInt.asUintN(8, ret));
        }
      } catch (err) {
        if (err && err.message === "KARYON_CONTRACT_TRAP") { exitCode = "101"; posixExitCode = 101; }
        else { runtimeError = String(err); exitCode = "1"; posixExitCode = 1; }
      }
    }
    const tRun1 = performance.now();

    const sections = parseWasmSections(packedWasm);
    const pseudo = mod.fns.map(projectFn).join("\n\n");
    const canonSrc = `(mod ${mod.name} ${mod.fns.map(f => toCanon(f.raw)).join(" ")})`;

    return {
      ok: true, mod, packedWasm, sections, idxObj, provObj, wat, pseudo, canonSrc,
      stdout, exitCode, posixExitCode, trapError, runtimeError,
      timings: { checkMs: +(tCheck - t0).toFixed(2), buildMs: +(tBuild - t0).toFixed(2), runMs: +(tRun1 - tRun0).toFixed(2) },
    };
  }

  function readIndexOnly(wasmBytes) {
    const secs = parseWasmSections(wasmBytes);
    const byName = Object.fromEntries(secs.map(s => [s.name, s]));
    const idx = JSON.parse(new TextDecoder().decode(byName["karyon.idx"].data));
    const prov = JSON.parse(new TextDecoder().decode(byName["karyon.prov"].data));
    return { idx, prov, secs, byName };
  }

  // Decode the emitter's instruction subset directly from the packed file. One WAT
  // line can stand for many instructions, especially for contracts and loops.
  function disassemble({ packedWasm: wasm, sections, idxObj }) {
    const code = sections.find(s => s.id === 10);
    const names = ["env.print_i64", "env.print_f64", "env.trap", "env.alloc", ...idxObj.order];
    const mnemonics = {
      0x00: "unreachable", 0x02: "block", 0x03: "loop", 0x04: "if", 0x05: "else", 0x0b: "end",
      0x0c: "br", 0x0d: "br_if", 0x0f: "return", 0x10: "call", 0x1a: "drop",
      0x20: "local.get", 0x21: "local.set", 0x2b: "f64.load", 0x2d: "i32.load8_u",
      0x39: "f64.store", 0x3a: "i32.store8", 0x41: "i32.const", 0x42: "i64.const", 0x44: "f64.const",
      0x45: "i32.eqz", 0x46: "i32.eq", 0x47: "i32.ne", 0x49: "i32.lt_u", 0x4b: "i32.gt_u",
      0x4d: "i32.le_u", 0x4f: "i32.ge_u", 0x51: "i64.eq", 0x52: "i64.ne", 0x53: "i64.lt_s",
      0x55: "i64.gt_s", 0x57: "i64.le_s", 0x59: "i64.ge_s", 0x61: "f64.eq", 0x62: "f64.ne",
      0x63: "f64.lt", 0x64: "f64.gt", 0x65: "f64.le", 0x66: "f64.ge", 0x6a: "i32.add",
      0x71: "i32.and", 0x72: "i32.or", 0x74: "i32.shl", 0x7c: "i64.add", 0x7d: "i64.sub",
      0x7e: "i64.mul", 0x7f: "i64.div_s", 0x81: "i64.rem_s", 0x9a: "f64.neg", 0xa0: "f64.add",
      0xa1: "f64.sub", 0xa2: "f64.mul", 0xa3: "f64.div", 0xa7: "i32.wrap_i64",
      0xad: "i64.extend_i32_u", 0xb0: "i64.trunc_f64_s", 0xb9: "f64.convert_i64_s",
    };
    const view = new DataView(wasm.buffer, wasm.byteOffset, wasm.byteLength);
    const codeEnd = code.offset + code.totalBytes;
    let pos = codeEnd - code.payloadBytes;
    function readLeb(signed = false) {
      let value = 0n, shift = 0n, b;
      do {
        b = view.getUint8(pos++);
        value |= BigInt(b & 127) << shift;
        shift += 7n;
      } while (b & 128);
      return signed ? (b & 64 ? value - (1n << shift) : value) : Number(value);
    }
    if (readLeb() !== idxObj.order.length) throw new Error("Function count differs from index");
    return idxObj.order.map(name => {
      const size = readLeb(), end = pos + size, rows = [];
      if (end > codeEnd) throw new Error("Truncated Wasm body");
      for (let groups = readLeb(); groups > 0; groups--) { readLeb(); pos++; } // local count and type
      while (pos < end) {
        const offset = pos, op = wasm[pos++];
        let text = mnemonics[op];
        if (!text) throw new Error(`Unsupported opcode at ${offset}`);
        if (op >= 0x02 && op <= 0x04) {
          const type = wasm[pos++];
          if (type !== 0x40) text += ` (result ${WNAME[type]})`;
        } else if (op === 0x10) text += ` $${names[readLeb()]}`;
        else if ([0x0c, 0x0d, 0x20, 0x21].includes(op)) text += ` ${readLeb()}`;
        else if ([0x2b, 0x2d, 0x39, 0x3a].includes(op)) {
          const align = readLeb();
          text += ` offset=${readLeb()} align=${2 ** align}`;
        } else if (op === 0x41 || op === 0x42) text += ` ${readLeb(true)}`;
        else if (op === 0x44) {
          text += ` ${formatFloat(view.getFloat64(pos, true))}`;
          pos += 8;
        }
        rows.push({ offset, bytes: wasm.slice(offset, pos), text });
      }
      if (pos !== end || wasm[end - 1] !== 0x0b) throw new Error("Invalid Wasm body boundary");
      return { name, rows };
    });
  }

  // Index-level checks only. No decompression, execution, or claim that the
  // compressed AST contents match the indexed function hashes.
  async function verifyBinary(packedWasm) {
    const checks = { custom: false, merkle: false, sha256: false, partition: false };
    if (!WebAssembly.validate(packedWasm)) return checks;
    let index;
    try { index = readIndexOnly(packedWasm); } catch { return checks; }
    const { idx, prov, secs, byName } = index;
    const required = ["karyon.idx", "karyon.ast", "karyon.prov"];
    checks.custom = required.every(name => secs.filter(s => s.name === name).length === 1 &&
      byName[name].id === 0 && !byName[name].runtimeLoaded);
    if (!checks.custom) return checks;

    const clean = new Uint8Array(packedWasm.length - required.reduce((n, name) => n + byName[name].totalBytes, 0));
    clean.set(packedWasm.subarray(0, 8));
    let pos = 8;
    for (const s of secs) {
      if (required.includes(s.name)) continue;
      clean.set(s.rawSection, pos);
      pos += s.totalBytes;
    }
    checks.sha256 = await sha256Hex(clean) === prov?.clean_wasm_sha256;
    const fns = idx?.functions;
    if (!Array.isArray(fns) || !fns.length || !fns.every(f => typeof f?.name === "string" &&
      IDENT_RE.test(f.name) && typeof f.hash === "string" && /^[0-9a-f]{64}$/.test(f.hash))) return checks;
    const input = [...fns].sort((a, b) => cmpCodepoint(a.name, b.name)).map(f => `${f.name}:${f.hash}`).join("\n");
    const root = await sha256Hex(input);
    checks.merkle = root === idx.merkle_root && root === prov?.merkle_root && new Set(fns.map(f => f.name)).size === fns.length;
    let end = 0;
    const astSize = byName["karyon.ast"].data.length;
    checks.partition = [...fns].sort((a, b) => a.ast_offset - b.ast_offset).every(f => {
      if (f.ast_offset !== end || !Number.isSafeInteger(f.ast_len) || f.ast_len <= 0) return false;
      end += f.ast_len;
      return end <= astSize;
    }) && end === astSize && end === prov?.ast_compressed_bytes;
    return checks;
  }

  function findEntryStrict(idx, target) {
    const raw = String(target || "");
    const t = raw.replace(/^#/, "");
    if (!t) throw { diagnostics: [{ code: "E_NOT_FOUND", fn: "<module>", message: "Empty function name or hash target" }] };
    const exact = idx.functions.filter(f => f.name === raw || f.hash === t);
    if (exact.length === 1) return exact[0];
    if (exact.length > 1) throw { diagnostics: [{ code: "E_AMBIGUOUS", fn: "<module>", message: `Ambiguous target '${raw}'` }] };
    const pref = idx.functions.filter(f => f.hash.startsWith(t));
    if (pref.length === 1) return pref[0];
    if (pref.length > 1) throw { diagnostics: [{ code: "E_AMBIGUOUS", fn: "<module>", message: `Hash prefix '${raw}' matches multiple functions` }] };
    throw { diagnostics: [{ code: "E_NOT_FOUND", fn: "<module>", message: `Function or hash '${raw}' not found` }] };
  }

  async function unfoldSingleFn(wasmBytes, fnName) {
    const { idx, prov, byName } = readIndexOnly(wasmBytes);
    const entry = findEntryStrict(idx, fnName);
    const slice = byName["karyon.ast"].data.slice(entry.ast_offset, entry.ast_offset + entry.ast_len);
    const raw = await decompressBytes(slice, prov.ast_compression);
    return { entry, src: new TextDecoder().decode(raw), bytesRead: entry.ast_len, totalAstBytes: byName["karyon.ast"].data.length };
  }

  async function patchBinary(wasmBytes, fnName, newFnSrc, tier) {
    const { idx, prov, byName } = readIndexOnly(wasmBytes);
    const targetEntry = findEntryStrict(idx, fnName);
    const origName = targetEntry.name;
    const forms = parseSexpr(newFnSrc);
    if (forms.length !== 1) throw { diagnostics: [{ code: "E_PARSE", fn: origName, message: "Patch must contain exactly one (fn ...) form" }] };
    const parsed = parseFnDef(forms[0]);
    const fnSrcs = new Map();
    for (const f of idx.functions) {
      const slice = byName["karyon.ast"].data.slice(f.ast_offset, f.ast_offset + f.ast_len);
      fnSrcs.set(f.name, new TextDecoder().decode(await decompressBytes(slice, prov.ast_compression)));
    }
    let order = [...idx.order];
    if (parsed.name !== origName) { order = order.map(n => (n === origName ? parsed.name : n)); fnSrcs.delete(origName); }
    fnSrcs.set(parsed.name, toCanon(parsed.raw));
    const fullSrc = `(mod ${idx.module} ${order.map(n => fnSrcs.get(n)).join(" ")})`;
    return buildAndRun(fullSrc, tier || prov.tier);
  }

  const EXAMPLES = {
    sieve: {
      label: "Sieve (N=200k)",
      desc: "Counts primes up to 200,000 (17,984). Browser workload scaled from N=5M for interactive responsiveness.",
      code: `(mod sieve
  (fn mark_composites ((flags buf_u8) (n i64)) void (write)
    (pre (> n 1))
    (mut p 2)
    (while (<= (* p p) n)
      (if (== (get flags p) (i2u8 0))
        (for (m (* p p) (+ n 1) p)
          (put flags m (i2u8 1))))
      (set p (+ p 1))))

  (fn count_primes ((n i64)) i64 (alloc write)
    (pre (> n 1))
    (post (>= res 0))
    (let flags (new_u8 (+ n 1)))
    (mark_composites flags n)
    (mut cnt 0)
    (for (i 2 (+ n 1))
      (if (== (get flags i) (i2u8 0))
        (set cnt (+ cnt 1))))
    (free flags)
    cnt)

  (fn main () i64 (alloc io write)
    (print_i64 (count_primes 200000))
    0))`,
    },
    mandelbrot: {
      label: "Mandelbrot (200x200)",
      desc: "Strictly pure () floating-point escape kernel (browser workload scaled from 800x800).",
      code: `(mod mandelbrot
  (fn in_set ((cr f64) (ci f64) (max_iter i64)) i64 ()
    (pre (> max_iter 0))
    (post (|| (== res 0) (== res 1)))
    (mut zr 0.0)
    (mut zi 0.0)
    (for (k 0 max_iter)
      (let zr2 (* zr zr))
      (let zi2 (* zi zi))
      (if (> (+ zr2 zi2) 4.0)
        (ret 0))
      (set zi (+ (* (* 2.0 zr) zi) ci))
      (set zr (+ (- zr2 zi2) cr)))
    1)

  (fn count_pixels ((size i64) (max_iter i64)) i64 ()
    (pre (> size 0))
    (let inv (/ 1.0 (i2f size)))
    (mut total 0)
    (for (y 0 size)
      (let ci (- (* (* (i2f y) inv) 3.0) 1.5))
      (for (x 0 size)
        (let cr (- (* (* (i2f x) inv) 3.0) 2.0))
        (set total (+ total (in_set cr ci max_iter)))))
    total)

  (fn main () i64 (io)
    (print_i64 (count_pixels 200 100))
    0))`,
    },
    matmul: {
      label: "Matmul (64x64)",
      desc: "Dense 64x64 f64 matrix multiply showing (write) vs (alloc write) effect boundaries.",
      code: `(mod matmul
  (fn fill_a ((a buf_f64) (n i64)) void (write)
    (pre (> n 0))
    (for (i 0 n)
      (for (j 0 n)
        (put a (+ (* i n) j) (/ (i2f (% (+ (* i 7) (* j 13)) 97)) 97.0)))))

  (fn fill_b ((b buf_f64) (n i64)) void (write)
    (pre (> n 0))
    (for (i 0 n)
      (for (j 0 n)
        (put b (+ (* i n) j) (/ (i2f (% (+ (* i 11) (* j 5)) 89)) 89.0)))))

  (fn mul_sum ((a buf_f64) (b buf_f64) (c buf_f64) (n i64)) f64 (write)
    (pre (> n 0))
    (for (i 0 n)
      (let row (* i n))
      (for (k 0 n)
        (let aik (get a (+ row k)))
        (let brow (* k n))
        (for (j 0 n)
          (let idx (+ row j))
          (put c idx (+ (get c idx) (* aik (get b (+ brow j))))))))
    (mut acc 0.0)
    (for (t 0 (* n n))
      (set acc (+ acc (get c t))))
    acc)

  (fn main () i64 (alloc io write)
    (let n 64)
    (let nn (* n n))
    (let a (new_f64 nn))
    (let b (new_f64 nn))
    (let c (new_f64 nn))
    (fill_a a n)
    (fill_b b n)
    (print_f64 (mul_sum a b c n))
    (free a) (free b) (free c)
    0))`,
    },
    patch_demo: {
      label: "42 -> 63 Patch Demo",
      desc: "Compile this binary, then switch to 'Live Binary Patcher' and change (* x 2) to (* x 3).",
      code: `(mod calc
  (fn scale ((x i64)) i64 ()
    (pre (>= x 0))
    (post (>= res 0))
    (* x 2))

  (fn main () i64 (io)
    (print_i64 (scale 21))
    0))`,
    },
    effect_err: {
      label: "Effect Error (E_EFFECT)",
      desc: "Pure () function attempts I/O -> rejected statically with structured JSON E_EFFECT.",
      code: `(mod effect_demo
  (fn pure_double ((x i64)) i64 ()
    (pre (>= x 0))
    (print_i64 x)
    (* x 2))

  (fn main () i64 (io)
    (print_i64 (pure_double 21))
    0))`,
    },
    contract_trap: {
      label: "Contract Trap (Tier 0)",
      desc: "Calls (pre (> x 0)) with -5 -> traps in Tier 0 (exit 101); elided cleanly in Tier 1 (-10).",
      code: `(mod contract_demo
  (fn positive_double ((x i64)) i64 ()
    (pre (> x 0))
    (post (== res (* x 2)))
    (* x 2))

  (fn main () i64 (io)
    (print_i64 (positive_double -5))
    0))`,
    },
  };

  globalScope.KaryonPlayground = { buildAndRun, readIndexOnly, unfoldSingleFn, patchBinary, EXAMPLES, disassemble, verifyBinary };
})(typeof window !== "undefined" ? window : globalThis);
