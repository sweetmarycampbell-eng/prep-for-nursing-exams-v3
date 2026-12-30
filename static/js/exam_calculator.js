/* Exam calculator: recursive-descent parser with standard operator precedence. */
(function (root) {
  const OPERATORS = { "+": "+", "-": "-", "−": "-", "*": "*", "×": "*", "/": "/", "÷": "/" };
  const SYMBOLS = { "+": "+", "-": "−", "*": "×", "/": "÷" };

  function tokenize(source) {
    const tokens = [];
    let index = 0;
    while (index < source.length) {
      const char = source[index];
      if (char === " ") { index += 1; continue; }
      if (Object.prototype.hasOwnProperty.call(OPERATORS, char)) {
        tokens.push({ type: "op", value: OPERATORS[char] });
        index += 1;
        continue;
      }
      const match = /^(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?/.exec(source.slice(index));
      if (!match) throw new Error("Invalid expression");
      tokens.push({ type: "num", value: Number(match[0]) });
      index += match[0].length;
    }
    return tokens;
  }

  function evaluate(source) {
    const tokens = tokenize(String(source));
    let position = 0;
    const peekOp = (ops) => {
      const token = tokens[position];
      return token && token.type === "op" && ops.includes(token.value) ? token.value : null;
    };
    const factor = () => {
      if (peekOp(["-"])) { position += 1; return -factor(); }
      if (peekOp(["+"])) { position += 1; return factor(); }
      const token = tokens[position];
      if (!token || token.type !== "num") throw new Error("Invalid expression");
      position += 1;
      return token.value;
    };
    const term = () => {
      let value = factor();
      let op;
      while ((op = peekOp(["*", "/"]))) {
        position += 1;
        const right = factor();
        if (op === "/" && right === 0) throw new Error("Division by zero");
        value = op === "*" ? value * right : value / right;
      }
      return value;
    };
    let value = term();
    let op;
    while ((op = peekOp(["+", "-"]))) {
      position += 1;
      const right = term();
      value = op === "+" ? value + right : value - right;
    }
    if (position !== tokens.length || !Number.isFinite(value)) throw new Error("Invalid expression");
    return value;
  }

  function format(value) {
    const rounded = Number(value.toPrecision(12));
    return String(Object.is(rounded, -0) ? 0 : rounded);
  }

  function createCalculator() {
    let expression = "";
    let finished = false;
    let error = false;
    const last = () => expression.slice(-1);
    const endsWithOp = () => expression !== "" && Object.prototype.hasOwnProperty.call(OPERATORS, last());
    const currentNumber = () => (/[\d.]*$/.exec(expression) || [""])[0];
    const reset = () => { expression = ""; finished = false; error = false; };

    return {
      display() { return error ? "Error" : (expression || "0"); },
      clear: reset,
      backspace() {
        if (error) return reset();
        finished = false;
        expression = expression.slice(0, -1);
      },
      press(key) {
        if (key === "Del" || key === "⌫") return this.backspace();
        if (/^[0-9.]$/.test(key)) {
          if (finished || error) reset();
          const number = currentNumber();
          if (expression.length >= 60) return;
          if (key === ".") {
            if (!number.includes(".")) expression += number ? "." : "0.";
          } else if (number === "0") expression = expression.slice(0, -1) + key;
          else expression += key;
          return;
        }
        if (!Object.prototype.hasOwnProperty.call(OPERATORS, key)) return;
        const op = OPERATORS[key];
        if (error) reset();
        finished = false;
        if (expression === "") {
          expression = op === "-" ? SYMBOLS["-"] : "0" + SYMBOLS[op];
          return;
        }
        if (endsWithOp()) {
          const before = expression.slice(0, -1);
          const previous = OPERATORS[last()];
          if (op === "-" && (previous === "*" || previous === "/")) { expression += SYMBOLS["-"]; return; }
          expression = before.replace(/[+−×÷]+$/, "");
          if (expression === "" && op !== "-") expression = "0";
        }
        expression += SYMBOLS[op];
      },
      equals() {
        if (error || expression === "" || finished) return;
        try {
          expression = format(evaluate(expression)).replace(/^-/, SYMBOLS["-"]);
          finished = true;
        } catch (failure) {
          expression = "";
          error = true;
        }
      }
    };
  }

  const api = { evaluate, format, createCalculator };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.ExamCalculator = api;
})(typeof window !== "undefined" ? window : globalThis);
