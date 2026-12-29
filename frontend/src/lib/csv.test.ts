import assert from "node:assert/strict";
import test from "node:test";
import { csvCell, toCsv } from "./csv";

test("csvCell leaves plain text and numbers alone", () => {
  assert.equal(csvCell("stop_loss"), "stop_loss");
  assert.equal(csvCell(64123.5), "64123.5");
  assert.equal(csvCell(0), "0");
});

test("csvCell writes negative numbers as numbers, not as neutralised text", () => {
  assert.equal(csvCell(-12.5), "-12.5");
  assert.equal(csvCell(-0.0001), "-0.0001");
});

test("csvCell neutralises every formula prefix in text", () => {
  assert.equal(csvCell("=HYPERLINK(\"http://x\")"), `"'=HYPERLINK(""http://x"")"`);
  assert.equal(csvCell("+1+1"), "'+1+1");
  assert.equal(csvCell("-2+3"), "'-2+3");
  assert.equal(csvCell("@SUM(A1:A2)"), "'@SUM(A1:A2)");
  assert.equal(csvCell("\t=1"), "'\t=1");
  assert.equal(csvCell("\r=1"), "' | =1");
});

test("csvCell neutralises text that only looks like a negative number", () => {
  // A string is never re-typed as a number: text stays text.
  assert.equal(csvCell("-5"), "'-5");
});

test("csvCell only checks the first character", () => {
  assert.equal(csvCell("a=b"), "a=b");
  assert.equal(csvCell("RSI < 30 and +DI rising"), "RSI < 30 and +DI rising");
  assert.equal(csvCell(" =1"), " =1");
});

test("csvCell quotes commas and doubles embedded quotes", () => {
  assert.equal(csvCell("a,b"), `"a,b"`);
  assert.equal(csvCell('say "hi"'), `"say ""hi"""`);
});

test("csvCell flattens newlines so a row stays one line", () => {
  assert.equal(csvCell("line one\nline two"), "line one | line two");
  assert.equal(csvCell("a\r\nb"), "a | b");
});

test("csvCell writes empty, null and non-finite values as an empty field", () => {
  assert.equal(csvCell(null), "");
  assert.equal(csvCell(undefined), "");
  assert.equal(csvCell(""), "");
  assert.equal(csvCell(Number.NaN), "");
  assert.equal(csvCell(Number.POSITIVE_INFINITY), "");
});

test("toCsv joins a header and rows with commas and newlines", () => {
  assert.equal(
    toCsv(["a", "b"], [
      [1, "x"],
      [-2, "=y"],
    ]),
    "a,b\n1,x\n-2,'=y",
  );
  assert.equal(toCsv(["only"], []), "only");
});
