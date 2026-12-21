import tempfile
import shutil
from pathlib import Path
import pytest
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4
from fastapi.testclient import TestClient

import app as fastapi_app
import parser as lab_parser


def _make_pdf(path: Path, lines: list[str]) -> Path:
    c = canvas.Canvas(str(path), pagesize=A4)
    y = 780
    for line in lines:
        c.drawString(40, y, line)
        y -= 18
    c.save()
    return path


def test_metadata_excludes_lab_support_phones_and_fake_defaults():
    meta = lab_parser.extract_patient_metadata(
        "Patient Name : Arjun (8Y/M)\nThyrocare Contact: 9870666333\nSample Collected on (SCT) : 16 Dec 2026 17:15"
    )
    assert meta["patient_name"] == "Arjun"
    assert meta["gender"] == "MALE"
    assert meta["age_gender"] == "8"
    assert meta["phone"] == ""
    assert meta["dob"] == ""
    assert meta["clinical_notes"] == ""
    assert meta["collection_hour"] == 17


def test_dht_age_and_gender_brackets():
    dht_block = [
        "Bio. Ref. Interval. :-",
        "Male:",
        "(1-9 yrs): 0 - 85.7 pg/mL || (10-14 yrs): 11.1 - 875.6 pg/mL",
        "(15-18 yrs): 70.3 - 1260.9 pg/mL || (19-89 yrs): 143 - 842 pg/mL",
        "Female:",
        "(2-9 yrs): 0 - 88.9 pg/mL || (18-50 yrs): 0 - 596 pg/mL",
        "(51-83 yrs): 0 - 431 pg/mL",
    ]
    assert lab_parser._extract_ref_from_block(dht_block, gender="MALE", age=8) == "0 - 85.7"
    assert lab_parser._extract_ref_from_block(dht_block, gender="MALE", age=30) == "143 - 842"
    assert lab_parser._extract_ref_from_block(dht_block, gender="FEMALE", age=65) == "0 - 431"


def test_testosterone_adult_vs_pediatric_brackets():
    t_block = [
        "Bio. Ref. Interval. :-",
        "Adult Male",
        "21 - 49 Yrs : 164.94 - 753.38 || 50 - 89 Yrs : 86.49 - 788.22",
        "Adult Female",
        "Pre-Menopause : 12.09 - 59.46 || Post-Menopause: < 7.00 - 48.93",
        "Boys",
        "2-10 Years : < 7.00 - 25.91",
        "16-21 Years : 118.22 - 948.56",
        "Girls",
        "16-21 Years : 17.55 - 50.41",
    ]
    assert lab_parser._extract_ref_from_block(t_block, gender="FEMALE", age=26) == "12.09 - 59.46"
    assert lab_parser._extract_ref_from_block(t_block, gender="FEMALE", age=55) == "< 7.00 - 48.93"
    assert lab_parser._extract_ref_from_block(t_block, gender="MALE", age=30) == "164.94 - 753.38"
    assert lab_parser._extract_ref_from_block(t_block, gender="MALE", age=18) == "118.22 - 948.56"
    assert lab_parser._extract_ref_from_block(t_block, gender="FEMALE", age=18) == "17.55 - 50.41"


def test_cross_patient_merge_rejected():
    td = tempfile.mkdtemp()
    try:
        p1 = _make_pdf(Path(td) / "p1.pdf", [
            "Patient Name : Mohan D (20Y/M)",
            "TEST NAME   VALUE   UNITS   Bio. Ref. Interval.",
            "HEMOGLOBIN   15.0   g/dL   13.0-17.0",
            "CALCIUM   9.5   mg/dL   8.8-10.6",
        ])
        p2 = _make_pdf(Path(td) / "p2.pdf", [
            "Patient Name : Kavi Priya (31Y/F)",
            "TEST NAME   VALUE   UNITS   Bio. Ref. Interval.",
            "HEMOGLOBIN   11.7   g/dL   12.0-15.0",
            "FERRITIN   166   ng/mL   10-291",
        ])
        with pytest.raises(ValueError, match="Patient mismatch"):
            lab_parser.process_multiple_documents([str(p1), str(p2)], td)
    finally:
        shutil.rmtree(td, ignore_errors=True)


def test_api_upload_security_and_validation():
    client = TestClient(fastapi_app.app)

    # Empty PDF -> 400
    r_empty = client.post("/api/upload", files=[("files", ("empty.pdf", b"", "application/pdf"))])
    assert r_empty.status_code == 400

    # Corrupt PDF -> 400
    r_bad = client.post("/api/upload", files=[("files", ("bad.pdf", b"%PDF-1.4\ngarbage", "application/pdf"))])
    assert r_bad.status_code == 400

    # Disallowed HTML upload -> 415
    r_html = client.post("/api/upload", files=[("files", ("evil.html", b"<script>1</script>", "text/html"))])
    assert r_html.status_code == 415

    # Public /uploads mount removed -> 404
    r_pub = client.get("/uploads/evil.html")
    assert r_pub.status_code == 404

    # Security headers present
    r_home = client.get("/")
    assert r_home.status_code == 200
    assert r_home.headers.get("X-Content-Type-Options") == "nosniff"
    assert r_home.headers.get("X-Frame-Options") == "SAMEORIGIN"

    # Malformed JSON -> 400 on all API endpoints
    for ep in ["/api/export-pdf", "/api/export-word", "/api/save-to-database"]:
        r_j = client.post(ep, content="{bad", headers={"Content-Type": "application/json"})
        assert r_j.status_code == 400

    # Sample endpoint uses /api/preview-image/{session_id}/... and serves reachable PNGs
    r_samp = client.get("/api/sample")
    assert r_samp.status_code == 200
    samp_data = r_samp.json()
    assert samp_data["preview_images"]
    assert samp_data["preview_images"][0].startswith("/api/preview-image/")
    r_img = client.get(samp_data["preview_images"][0])
    assert r_img.status_code == 200
    assert r_img.headers.get("X-Content-Type-Options") == "nosniff"

    # Non-lab PDF -> 422
    td = tempfile.mkdtemp()
    try:
        nonlab = _make_pdf(Path(td) / "invoice.pdf", [
            "Quarterly Sales Invoice 2026",
            "Iron Man Action Figure Qty 5 Price 1200",
        ])
        with open(nonlab, "rb") as f:
            r_nl = client.post("/api/upload", files=[("files", ("invoice.pdf", f, "application/pdf"))])
        assert r_nl.status_code == 422
    finally:
        shutil.rmtree(td, ignore_errors=True)
