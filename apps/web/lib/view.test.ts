import assert from "node:assert/strict";
import { test } from "node:test";
import { fit, pan, window, zoom } from "./view.ts";

const A = 1.5;
const near = (a: number, b: number) => assert.ok(Math.abs(a - b) < 1e-9, `${a} != ${b}`);

test("fit contains the layout and keeps the canvas aspect", () => {
  const v = fit([0, 0, 10, 5], A);
  const [x0, y0, x1, y1] = window(v, A);
  assert.ok(x0 < 0 && y0 < 0 && x1 > 10 && y1 > 5);
  near((x1 - x0) / (y1 - y0), A);
});

test("zoom keeps the point under the cursor fixed", () => {
  const f = fit([0, 0, 100, 60], A);
  for (const [fx, fy] of [[0.5, 0.5], [0.1, 0.9], [0.8, 0.2]] as const) {
    const [x0, y0, x1, y1] = window(f, A);
    const px = x0 + fx * (x1 - x0), py = y1 - fy * (y1 - y0);
    const z = zoom(f, A, 2, fx, fy, f);
    const [a0, b0, a1, b1] = window(z, A);
    near(a0 + fx * (a1 - a0), px);
    near(b1 - fy * (b1 - b0), py);
    near(z.width, f.width / 2);
  }
});

test("zoom is clamped at both ends", () => {
  const f = fit([0, 0, 100, 60], A);
  assert.equal(zoom(f, A, 1e9, 0.5, 0.5, f).width, 0.05);
  assert.equal(zoom(f, A, 1e-9, 0.5, 0.5, f).width, f.width * 4);
});

test("dragging right moves the content right (the window left)", () => {
  const f = fit([0, 0, 100, 60], A);
  const p = pan(f, A, 90, 0, 900);
  near(p.cx, f.cx - f.width / 10);
  assert.equal(p.cy, f.cy);
  assert.ok(pan(f, A, 0, 60, 900).cy > f.cy); // dragging down shows what was above
});
