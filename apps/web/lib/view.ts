// Layout viewport maths (microns). The view is a centre and a width; the height follows the canvas aspect ratio.
export type View = { cx: number; cy: number; width: number };
export const MAX_ZOOM_OUT = 4; // times the fitted width
export const MIN_WIDTH_UM = 0.05;

export const fit = (bbox: [number, number, number, number], aspect: number): View => {
  const [x0, y0, x1, y1] = bbox;
  const w = Math.max(x1 - x0, (y1 - y0) * aspect, MIN_WIDTH_UM) * 1.05;
  return { cx: (x0 + x1) / 2, cy: (y0 + y1) / 2, width: w };
};

export const window = (v: View, aspect: number): [number, number, number, number] => {
  const h = v.width / aspect;
  return [v.cx - v.width / 2, v.cy - h / 2, v.cx + v.width / 2, v.cy + h / 2];
};

// Zoom by `factor` (>1 = in) keeping the layout point under the cursor (fx, fy in 0..1 of the canvas, y down) fixed.
export const zoom = (v: View, aspect: number, factor: number, fx: number, fy: number, fitted: View): View => {
  const width = Math.min(Math.max(v.width / factor, MIN_WIDTH_UM), fitted.width * MAX_ZOOM_OUT);
  const h0 = v.width / aspect, h1 = width / aspect;
  const px = v.cx - v.width / 2 + fx * v.width, py = v.cy + h0 / 2 - fy * h0;
  return { width, cx: px - fx * width + width / 2, cy: py + (fy * h1 - h1 / 2) };
};

// Drag by (dx, dy) canvas pixels: the content follows the pointer.
export const pan = (v: View, aspect: number, dx: number, dy: number, canvasW: number): View => {
  const per = v.width / canvasW;
  return { ...v, cx: v.cx - dx * per, cy: v.cy + dy * per };
};
export const asParams = (v: View, aspect: number, w: number, h: number): URLSearchParams => {
  const [x0, y0, x1, y1] = window(v, aspect);
  return new URLSearchParams({ x0: String(x0), y0: String(y0), x1: String(x1), y1: String(y1), w: String(w), h: String(h) });
};
