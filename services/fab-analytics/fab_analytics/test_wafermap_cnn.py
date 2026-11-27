import numpy as np
import pytest

pytest.importorskip("torch")
pytest.importorskip("timm")

from fab_analytics import wafermap  # noqa: E402
from fab_analytics.wafermap_cnn import CnnWaferMapClassifier, encode  # noqa: E402

CLASSES = ("none", "Center", "Edge-Ring", "Scratch")


def _data(n_train=30, n_test=10, seed=1):
    rng = np.random.default_rng(seed)
    tr, trl, te, tel = [], [], [], []
    for c in CLASSES:
        for i in range(n_train + n_test):
            m = wafermap.synth_wafer_map(c, rng, size=int(rng.choice([34, 40, 48])))
            (tr if i < n_train else te).append(m)
            (trl if i < n_train else tel).append(c)
    return tr, trl, te, tel


@pytest.fixture(scope="module")
def fitted():
    tr, trl, te, tel = _data()
    return CnnWaferMapClassifier(epochs=12).fit(tr, trl), te, tel


def test_encode_shape_independent_of_map_size_and_rejects_bad_maps():
    rng = np.random.default_rng(0)
    a = encode(wafermap.synth_wafer_map("Center", rng, 30))
    b = encode(wafermap.synth_wafer_map("Center", rng, 90))
    assert a.shape == b.shape == (3, 64, 64)
    with pytest.raises(ValueError):
        encode(np.zeros((5, 5)))
    with pytest.raises(ValueError):
        encode(np.full((5, 5), 3))
    with pytest.raises(ValueError):
        encode(np.ones(5))


def test_cnn_matches_classifier_surface_and_is_accurate_on_synthetic(fitted):
    clf, te, tel = fitted
    out = clf.predict_with_confidence(te)
    assert all(lab in CLASSES and 0.0 <= p <= 1.0 for lab, p in out)
    assert clf.predict(te) == [lab for lab, _ in out]
    assert np.mean([a == b for a, b in zip(clf.predict(te), tel, strict=True)]) >= 0.85


def test_cnn_is_deterministic_for_a_seed():
    tr, trl, te, _ = _data(n_train=8, n_test=3)
    a = CnnWaferMapClassifier(epochs=2, seed=3).fit(tr, trl).predict_with_confidence(te)
    b = CnnWaferMapClassifier(epochs=2, seed=3).fit(tr, trl).predict_with_confidence(te)
    assert a == b


def test_save_load_roundtrip(fitted, tmp_path):
    clf, te, _ = fitted
    clf.save(tmp_path / "m.pt")
    again = CnnWaferMapClassifier.load(tmp_path / "m.pt")
    assert again.predict_with_confidence(te) == clf.predict_with_confidence(te)


def test_unfitted_and_bad_fit_inputs_raise():
    with pytest.raises(RuntimeError):
        CnnWaferMapClassifier().predict([np.ones((5, 5))])
    with pytest.raises(ValueError):
        CnnWaferMapClassifier().fit([], [])


def test_factory_and_mcp_dispatch_accept_the_cnn(fitted):
    from mcp_fab.tools import FabServices, dispatch

    assert isinstance(wafermap.make_classifier("rf"), wafermap.WaferMapClassifier)
    assert isinstance(wafermap.make_classifier("cnn", epochs=1), CnnWaferMapClassifier)
    with pytest.raises(ValueError):
        wafermap.make_classifier("svm")
    clf, te, _ = fitted
    r = dispatch(
        FabServices(wafer_classifier=clf), "a", "classify_wafer_map",
        {"wafer_map": te[0].tolist()}, authorize=lambda *_: True,
    )  # fmt: skip
    assert r["label"] in CLASSES and r["label_source"] == "model"
