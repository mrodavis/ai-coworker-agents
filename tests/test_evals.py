from coworker import evals


def test_offline_eval_suite_passes():
    report = evals.run(live=False)
    assert report["failures"] == 0, [c for c in report["cases"] if not c.get("pass", True)]
