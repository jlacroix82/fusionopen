import pytest

from fusionopen.evaluation import compare


def case(i, old, new, family="coding", seconds=1):
    return {"id": str(i), "family": family,
            "baseline": {"status": old, "seconds": 1, "devices": 2},
            "candidate": {"status": new, "seconds": seconds, "devices": 8}}


def test_better_score_cannot_hide_errors_and_regressions():
    report = {"cases": [case(1, "pass", "timeout", "tools", 30),
                        case(2, "fail", "pass"), case(3, "fail", "pass"), case(4, "fail", "error")]}
    out = compare(report)
    assert out["candidate"]["pass_rate"] == .5
    assert out["candidate"]["device_hours"] == pytest.approx(33 * 8 / 3600)
    assert "regression in tools" in out["holds"]
    assert "more errors" in out["holds"] and "more timeouts" in out["holds"]
    assert "p95 latency above limit" in out["holds"]
    assert out["recommendation"] == "hold"


def test_pairing_and_minimum_evidence():
    report = {"cases": [case(1, "fail", "pass")]}
    assert compare(report)["recommendation"] == "hold"
    assert compare(report, min_cases=1)["recommendation"] == "review candidate"
    with pytest.raises(ValueError):
        compare({"cases": report["cases"] * 2})
    del report["cases"][0]["baseline"]
    with pytest.raises(ValueError):
        compare(report)
