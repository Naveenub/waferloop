"""Bootstrap logic against an in-memory fake of the OpenFGA HTTP API (no server is run here)."""

import json
from pathlib import Path

import openfga_bootstrap as b
import pytest

HERE = Path(__file__).parent
MODEL = json.loads((HERE / "openfga-model.json").read_text())
FIX = json.loads((HERE / "openfga-dev-tuples.json").read_text())


class FakeFga:
    """Stores, models and tuples; `check` answers from `answers` (default: deny)."""

    def __init__(self, answers=None):
        self.stores, self.models, self.tuples, self.calls = {}, [], [], []
        self.answers = answers or {}

    def __call__(self, method, path, body):
        self.calls.append((method, path.split("?")[0]))
        if path == "/healthz":
            return {"status": "SERVING"}
        if path.startswith("/stores?"):
            return {"stores": [{"id": i, "name": n} for i, n in self.stores.items()]}
        if path == "/stores":
            self.stores["s1"] = body["name"]
            return {"id": "s1"}
        if path.endswith("/authorization-models?page_size=1"):
            return {"authorization_models": self.models[-1:]}
        if path.endswith("/authorization-models"):
            self.models.append({"id": f"m{len(self.models) + 1}", **body})
            return {"authorization_model_id": self.models[-1]["id"]}
        if path.endswith("/read"):
            return {"tuples": [{"key": t} for t in self.tuples]}
        if path.endswith("/write"):
            assert len(body["writes"]["tuple_keys"]) <= 100 and body["authorization_model_id"]
            self.tuples += body["writes"]["tuple_keys"]
            return {}
        if path.endswith("/check"):
            k = body["tuple_key"]
            return {"allowed": self.answers.get((k["user"], k["relation"], k["object"]), False)}
        raise AssertionError(path)


def _right_answers():
    return {(c["user"], c["relation"], c["object"]): c["allowed"] for c in FIX["checks"]}


def test_first_run_creates_everything_and_publishes_ids():
    fga, published = FakeFga(_right_answers()), []
    ids = b.bootstrap(fga, "waferloop", MODEL, FIX, published.append)
    assert ids == {"store_id": "s1", "model_id": "m1"} and published == [ids]
    assert len(fga.tuples) == len(FIX["tuples"])


def test_second_run_changes_nothing():
    fga = FakeFga(_right_answers())
    b.bootstrap(fga, "waferloop", MODEL, FIX, None)
    before = (dict(fga.stores), len(fga.models), len(fga.tuples))
    ids = b.bootstrap(fga, "waferloop", MODEL, FIX, None)
    assert (fga.stores, len(fga.models), len(fga.tuples)) == before and ids["model_id"] == "m1"


def test_changed_model_gets_a_new_id_and_only_missing_tuples_are_written():
    fga = FakeFga(_right_answers())
    b.bootstrap(fga, "waferloop", MODEL, FIX, None)
    newer = json.loads(json.dumps(MODEL))
    newer["type_definitions"].append({"type": "folder"})
    fga.tuples.pop()
    assert b.ensure_model(fga, "s1", newer) == "m2"
    assert b.ensure_tuples(fga, "s1", "m2", FIX["tuples"]) == 1


def test_server_adding_empty_fields_does_not_count_as_a_change():
    served = json.loads(json.dumps(MODEL))
    for t in served["type_definitions"]:
        t.setdefault("relations", {})
        t.setdefault("metadata", {"relations": {}})
    assert b.model_shape(served) == b.model_shape(MODEL)


def test_wrong_check_answer_fails_the_bootstrap():
    wrong = _right_answers()
    wrong[("user:dev-viewer", "can_edit", "project:demo")] = True
    with pytest.raises(RuntimeError, match="dev-viewer"):
        b.bootstrap(FakeFga(wrong), "waferloop", MODEL, FIX, None)


def test_fixtures_only_use_types_and_relations_in_the_model():
    types = {t["type"]: t.get("relations", {}) for t in MODEL["type_definitions"]}
    for t in FIX["tuples"] + FIX["checks"]:
        typ, _ = t["object"].split(":")
        assert t["relation"] in types[typ], t
