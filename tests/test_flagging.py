import pytest
import blood_tests_db as db


@pytest.mark.parametrize("val,min_v,max_v,rng,hour,expected", [
    ("5.0", None, 5.0, "< 5", None, "HIGH"),
    ("4.9", None, 5.0, "< 5", None, "NORMAL"),
    ("20.0", None, 20.0, "<= 20", None, "NORMAL"),
    ("20.1", None, 20.0, "<= 20", None, "HIGH"),
    ("> 100", 30.0, 100.0, "30 - 100", None, "HIGH"),
    ("< 30", 30.0, 100.0, "30 - 100", None, "LOW"),
    ("<= 30", 30.0, 100.0, "30 - 100", None, "NORMAL"),
    ("-1.0", 0.0, 10.0, "0 - 10", None, "LOW"),
    ("5.0", 5.0, 10.0, "5.0 - 10.0", None, "NORMAL"),
    ("10.0", 5.0, 10.0, "5.0 - 10.0", None, "NORMAL"),
    ("11,800", 4000.0, 11000.0, "4000 - 11000", None, "HIGH"),
    ("REACTIVE", None, None, "NON REACTIVE", None, "ABNORMAL"),
    ("POSITIVE", None, None, "NEGATIVE", None, "ABNORMAL"),
    ("EQUIVOCAL", None, None, "<0.90", None, "ABNORMAL"),
    ("NON REACTIVE", None, None, "NON REACTIVE", None, "NORMAL"),
    ("NEGATIVE", None, None, "NEGATIVE", None, "NORMAL"),
    ("—", 10.0, 20.0, "10 - 20", None, "NORMAL"),
    ("12.0", None, None, "6.00am to 10am: 6.02 - 18.4 | 4.00pm to 8pm: 2.68 - 10.5", 9, "NORMAL"),
    ("12.0", None, None, "6.00am to 10am: 6.02 - 18.4 | 4.00pm to 8pm: 2.68 - 10.5", 17, "HIGH"),
])
def test_determine_flag_gender(val, min_v, max_v, rng, hour, expected):
    assert db.determine_flag_gender(val, min_v, max_v, ref_range_str=rng, collection_hour=hour) == expected


def test_ensure_test_flag_preserves_elisa_od_ratio():
    t = {
        "parameter": "ANTI NUCLEAR ANTIBODIES (ANA)",
        "value": "0.4",
        "unit": "OD Ratio",
        "method": "E.L.I.S.A",
        "ref_range": "<0.90",
    }
    res = db.ensure_test_flag(t)
    assert res["unit"] == "OD Ratio"
    assert res["ref_range"] == "<0.90"
    assert res["flag"] == "NORMAL"


def test_ensure_test_flag_preserves_cmia_le_20():
    t = {
        "parameter": "ANTI NUCLEAR ANTIBODIES (ANA)",
        "value": "< 1",
        "unit": "AU/mL",
        "method": "C.M.I.A",
        "ref_range": "<= 20",
    }
    res = db.ensure_test_flag(t)
    assert res["unit"] == "AU/mL"
    assert res["ref_range"] == "<= 20"
    assert res["flag"] == "NORMAL"
