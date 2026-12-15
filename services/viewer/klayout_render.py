"""KLayout batch script for the P7 layout viewer. Run as `klayout -b -r klayout_render.py`.

KLayout is GPL: it runs only as this separate process, started by apps/api/viewers.py, and its code is never imported into
waferloop. Parameters come from environment variables (set by the API, never from a shell string):

    WL_VIEW_MODE   info | render
    WL_VIEW_GDS    the layout file
    WL_VIEW_OUT    where to write the result (JSON for info, PNG for render)
    WL_VIEW_BBOX   render only, optional: "x0,y0,x1,y1" in microns; unset = fit the whole layout
    WL_VIEW_SIZE   render only: "WIDTHxHEIGHT" pixels

Also runs under plain Python with the `klayout` pip module (used by the tests): same code path, same environment variables.
"""

from __future__ import annotations

import json
import os
import sys

try:  # inside the KLayout application
    import pya as db
    import pya as lay
except ImportError:  # the standalone pip module
    import klayout.db as db
    import klayout.lay as lay

MAX_LAYERS = 512


def _top_bbox(ly: db.Layout) -> db.DBox:
    box = db.DBox()
    for cell in ly.top_cells():
        box += cell.dbbox()
    return box


def info(gds: str, out: str) -> None:
    ly = db.Layout()
    ly.read(gds)
    box = _top_bbox(ly)
    if box.empty():
        raise SystemExit("layout is empty")
    layers = [
        {"layer": i.layer, "datatype": i.datatype, "name": i.name or ""}
        for i in list(ly.layer_infos())[:MAX_LAYERS]
    ]
    result = {
        "top_cell": ly.top_cells()[0].name if ly.top_cells() else "",
        "dbu": ly.dbu,
        "bbox": [box.left, box.bottom, box.right, box.top],
        "layers": layers,
    }
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f)


def render(gds: str, out: str, bbox: str, size: str) -> None:
    w, h = (int(v) for v in size.split("x"))
    view = lay.LayoutView()
    view.load_layout(gds, True)
    view.max_hier()
    if bbox:
        x0, y0, x1, y1 = (float(v) for v in bbox.split(","))
        view.zoom_box(db.DBox(x0, y0, x1, y1))
    else:
        view.zoom_fit()
    view.save_image(out, w, h)


def main() -> None:
    env = os.environ
    mode, gds, out = env["WL_VIEW_MODE"], env["WL_VIEW_GDS"], env["WL_VIEW_OUT"]
    if mode == "info":
        info(gds, out)
    elif mode == "render":
        render(gds, out, env.get("WL_VIEW_BBOX", ""), env["WL_VIEW_SIZE"])
    else:
        raise SystemExit("unknown mode")


# `klayout -b -r` runs the file with __name__ == "__main__"; so does plain python
if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001 - a non-zero exit is the API's signal
        print("klayout_render:", type(e).__name__, file=sys.stderr)
        raise SystemExit(1) from None
