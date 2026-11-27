from eval.fab_eval import GATES, run


def test_fab_gates_pass():
    metrics, ok = run()
    assert ok, {k: (metrics[k], v) for k, v in GATES.items()}
    assert metrics["excursion_false_alarm_rate"] <= 0.1
