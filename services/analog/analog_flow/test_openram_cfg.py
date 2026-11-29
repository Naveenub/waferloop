import pytest
from pydantic import ValidationError

from analog_flow.openram_cfg import OpenRamCfg, render_config


def test_renders_config():
    t = render_config(OpenRamCfg(name="sram_32x256", word_size=32, num_words=256))
    assert (
        "word_size = 32" in t
        and 'tech_name = "sky130"' in t
        and "use_nix = False" in t
        and "num_spare_cols = 1" in t
    )


@pytest.mark.parametrize(
    "bad",
    [{"num_words": 100}, {"name": 'x"; import os'}, {"tech_name": "gf180"}, {"word_size": 0}],
)
def test_rejects_bad_inputs(bad):
    base = {"name": "m", "word_size": 8, "num_words": 64}
    with pytest.raises(ValidationError):
        OpenRamCfg(**(base | bad))
