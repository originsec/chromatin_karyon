// The live editor handles a deliberately small, pure subset of Blood.
// One f64 parameter, one f64 expression. Emit instructions, never JS or eval.
import { utf8 } from './wasm.mjs';

const math = new Map([
  ['std.f64.abs', 0x99], ['std.f64.ceil', 0x9b], ['std.f64.floor', 0x9c],
  ['std.f64.sqrt', 0x9f]
]);
const comparisons = new Map([
  ['==', 0x61], ['!=', 0x62], ['<', 0x63], ['>', 0x64], ['<=', 0x65], ['>=', 0x66]
]);
const arithmetic = new Map([['+', 0xa0], ['-', 0xa1], ['*', 0xa2], ['/', 0xa3]]);

// The diagram and the emitter consume the same tree. Spans are half-open
// offsets into the expression in the editor (including grouped parentheses).
export function parseExpression(input, param) {
  if (utf8.encode(input).length > 1024) throw Error('Keep the expression under 1 KiB.');
  const matches = [...input.matchAll(/[a-zA-Z_][\w.]*|\d+(?:\.\d+)?|==|!=|<=|>=|\S/g)];
  const tokens = matches.map(m => m[0]);
  if (tokens.length > 192) throw Error('Use at most 192 tokens.');
  let i = 0;
  const node = (start,label,opcode,children=[]) => ({
    label, opcode, children, start, end: matches[i-1].index + tokens[i-1].length
  });
  const accept = token => {
    if (tokens[i] !== token) return false;
    i++;
    return true;
  };
  const expect = token => {
    if (!accept(token)) throw Error('Expected “' + token + '” ' + location() + '.');
  };
  const location = () => i < tokens.length ? 'near “' + tokens[i] + '”' : 'at the end';

  function atom() {
    const start = matches[i]?.index;
    const name = tokens[i];
    if (accept('-')) return node(start, '-', 0x9a, [atom()]);
    if (accept('(')) {
      const group = expression();
      expect(')');
      return node(start, group.label, group.opcode, group.children);
    }
    if (accept('if')) {
      const left = expression();
      const op = tokens[i++];
      if (!comparisons.has(op)) throw Error('Compare two numbers after “if”, e.g. r < 2.0.');
      const test = node(left.start,op,comparisons.get(op),[left,expression()]);
      expect('{');
      const yes = expression();
      expect('}');
      expect('else');
      expect('{');
      const no = expression();
      expect('}');
      return node(start,'if',0x04,[test,yes,no]);
    }
    if (accept(param)) return node(start,name,0x20);
    if (math.has(name)) {
      i++;
      expect('(');
      const arg = expression();
      expect(')');
      return node(start,name,math.get(name),[arg]);
    }
    if (/^\d/.test(name)) {
      if (!name.includes('.')) throw Error('Blood expects a decimal here. Try ' + name + '.0.');
      if (!Number.isFinite(Number(name))) throw Error('That number is too large.');
      i++;
      return node(start,name,0x44);
    }
    throw Error('Expected ' + param + ' or a decimal ' + location() + '.');
  }

  function expression(min = 1) {
    let root = atom();
    while (arithmetic.has(tokens[i])) {
      const op = tokens[i];
      const precedence = op === '*' || op === '/' ? 2 : 1;
      if (precedence < min) break;
      i++;
      root = node(root.start,op,arithmetic.get(op),[root,expression(precedence+1)]);
    }
    return root;
  }
  const tree = expression();
  if (i < tokens.length) throw Error('Unexpected token ' + location() + '.');
  return tree;
}

export function compileExpression(input,param) {
  const body = [0]; // zero local declarations
  function emit({label,children,opcode}) {
    if (opcode === 0x04) {
      emit(children[0]);
      body.push(opcode, 0x7c); // if (result f64)
      emit(children[1]);
      body.push(0x05); // else
      emit(children[2]);
      body.push(0x0b);
    } else if (opcode === 0x44) {
      const bytes = new Uint8Array(8);
      new DataView(bytes.buffer).setFloat64(0,Number(label),true);
      body.push(opcode,...bytes);
    } else if (opcode === 0x20) {
      body.push(opcode,0); // local.get 0
    } else {
      children.forEach(emit);
      body.push(opcode);
    }
  }
  emit(parseExpression(input,param));
  body.push(0x0b);
  return Uint8Array.from(body);
}
