"""Simulated SECS/GEM line for the P3 demo: no real equipment needed.

Route LITHO -> ETCH -> DEP. Metrology after ETCH (CD_nm). A `Fault` shifts one etch chamber from
a given wafer index onward, in both the sensor trace (rf_power_W) and the metrology (CD_nm), so
SPC, FDC and commonality analysis all have something real to find.
"""

import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid5

from fab_ingest.events import Measurement
from fab_ingest.gem import CEID_PROCESS_END, CEID_PROCESS_START, SecsMessage

TENANT_ID = UUID("00000000-0000-0000-0000-00000000fab1")
EQUIPMENT = {  # name -> (step, chambers)
    "LITHO-01": ("litho", ["A"]),
    "ETCH-01": ("etch", ["A", "B"]),
    "ETCH-02": ("etch", ["A", "B"]),
    "DEP-01": ("dep", ["A"]),
}
ROUTE = ("litho", "etch", "dep")
CD_NOMINAL, CD_SIGMA = 100.0, 0.8
RF_NOMINAL, RF_SIGMA = 500.0, 2.0
PRESSURE_NOMINAL, PRESSURE_SIGMA = 20.0, 0.3


def equipment_ids() -> dict[str, UUID]:
    return {n: uuid5(TENANT_ID, n) for n in EQUIPMENT}


@dataclass(frozen=True)
class Fault:
    equipment: str
    chamber: str
    start_wafer: int  # global wafer index (0-based) at which the fault begins
    cd_shift_nm: float = 2.5
    rf_shift_w: float = 12.0


@dataclass
class SimOutput:
    messages: list[SecsMessage]
    measurements: list[Measurement]
    fault: Fault | None


def simulate_line(
    n_lots: int = 20,
    wafers_per_lot: int = 5,
    fault: Fault | None = None,
    seed: int = 7,
    start: datetime = datetime(2026, 11, 1, 6, 0, tzinfo=UTC),
) -> SimOutput:
    rng = random.Random(seed)
    msgs: list[SecsMessage] = []
    meas: list[Measurement] = []
    t = start
    widx = 0
    for lot in range(n_lots):
        lot_id = f"L{lot:03d}"
        for slot in range(wafers_per_lot):
            wafer_id = f"{lot_id}-W{slot + 1:02d}"
            for step in ROUTE:
                candidates = [(n, c) for n, (s, cs) in EQUIPMENT.items() if s == step for c in cs]
                eq, ch = rng.choice(candidates)
                recipe = f"{step.upper()}_R1"
                t_in, t_out = t, t + timedelta(minutes=4)
                msgs.append(
                    SecsMessage(
                        6,
                        11,
                        eq,
                        t_in,
                        {
                            "ceid": CEID_PROCESS_START,
                            "lot_id": lot_id,
                            "wafer_id": wafer_id,
                            "step": step,
                            "recipe_id": recipe,
                            "chamber": ch,
                        },
                    )
                )
                faulty = (
                    fault is not None
                    and (eq, ch) == (fault.equipment, fault.chamber)
                    and widx >= fault.start_wafer
                )
                if step == "etch":
                    shift = fault.rf_shift_w if faulty and fault else 0.0
                    for k in range(3):
                        for param, nominal, sigma, sh in (
                            ("rf_power_W", RF_NOMINAL, RF_SIGMA, shift),
                            ("pressure_mTorr", PRESSURE_NOMINAL, PRESSURE_SIGMA, 0.0),
                        ):
                            msgs.append(
                                SecsMessage(
                                    6,
                                    1,
                                    eq,
                                    t_in + timedelta(minutes=k + 1),
                                    {
                                        "chamber": ch,
                                        "param": param,
                                        "value": rng.gauss(nominal + sh, sigma),
                                    },
                                )
                            )
                msgs.append(
                    SecsMessage(
                        6,
                        11,
                        eq,
                        t_out,
                        {"ceid": CEID_PROCESS_END, "wafer_id": wafer_id, "chamber": ch},
                    )
                )
                if step == "etch":
                    shift = fault.cd_shift_nm if faulty and fault else 0.0
                    meas.append(
                        Measurement(
                            tenant_id=TENANT_ID,
                            lot_id=lot_id,
                            wafer_id=wafer_id,
                            step="etch",
                            param="CD_nm",
                            site=0,
                            value=rng.gauss(CD_NOMINAL + shift, CD_SIGMA),
                            unit="nm",
                            ts=t_out + timedelta(minutes=10),
                        )
                    )
                t = t_out + timedelta(minutes=1)
            widx += 1
    msgs.sort(key=lambda m: m.ts)
    return SimOutput(msgs, meas, fault)
