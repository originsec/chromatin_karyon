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

export function compileExpression(input, param) {
  if (utf8.encode(input).length > 1024) throw Error('Keep the expression under 1 KiB.');
  const tokens = input.match(/[a-zA-Z_][\w.]*|\d+(?:\.\d+)?|==|!=|<=|>=|\S/g) ?? [];
  if (tokens.length > 192) throw Error('Use at most 192 tokens.');
  const body = [0]; // zero local declarations
  let i = 0;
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
    if (accept('-')) {
      atom();
      body.push(0x9a); // f64.neg
    } else if (accept('(')) {
      expression();
      expect(')');
    } else if (accept('if')) {
      expression();
      const op = comparisons.get(tokens[i++]);
      if (!op) throw Error('Compare two numbers after “if”, e.g. r < 2.0.');
      expression();
      body.push(op, 0x04, 0x7c); // if (result f64)
      expect('{');
      expression();
      expect('}');
      expect('else');
      body.push(0x05);
      expect('{');
      expression();
      expect('}');
      body.push(0x0b);
    } else if (accept(param)) {
      body.push(0x20, 0); // local.get 0
    } else if (math.has(tokens[i])) {
      const op = math.get(tokens[i++]);
      expect('(');
      expression();
      expect(')');
      body.push(op);
    } else if (/^\d/.test(tokens[i])) {
      const literal = tokens[i++];
      if (!literal.includes('.')) throw Error('Blood expects a decimal here. Try ' + literal + '.0.');
      const n = Number(literal);
      if (!Number.isFinite(n)) throw Error('That number is too large.');
      const bytes = new Uint8Array(8);
      new DataView(bytes.buffer).setFloat64(0, n, true);
      body.push(0x44, ...bytes);
    } else {
      throw Error('Expected ' + param + ' or a decimal ' + location() + '.');
    }
  }

  function expression(min = 1) {
    atom();
    while (arithmetic.has(tokens[i])) {
      const op = tokens[i];
      const precedence = op === '*' || op === '/' ? 2 : 1;
      if (precedence < min) break;
      i++;
      expression(precedence + 1);
      body.push(arithmetic.get(op));
    }
  }
  expression();
  if (i < tokens.length) throw Error('Unexpected token ' + location() + '.');
  body.push(0x0b);
  return Uint8Array.from(body);
}
