import io
import docx
import export_service
import word_export


def test_healthy_report_contains_no_fake_data_or_pii():
    payload = {
        "clinic": {"name": "Custom Clinic", "email": "care@custom.test", "phone": "+91 99999 00000"},
        "metadata": {},
        "tests": [
            {
                "category": "COMPLETE HEMOGRAM",
                "parameter": "HEMOGLOBIN",
                "value": "14.5",
                "unit": "g/dL",
                "ref_range": "13.0 - 17.0",
                "flag": "NORMAL",
                "method": "SLS-Hemoglobin Method",
            }
        ],
    }
    html = export_service.render_zylk_report_html(payload)
    assert "KANAGAVALLI K" not in html
    assert "21.747" not in html
    assert "9894377521" not in html
    assert "Custom Clinic" in html
    assert "care@custom.test" in html
    assert "All tested parameters are within the provided laboratory reference intervals." in html

    doc_bytes = word_export.generate_word_report_bytes(payload)
    d = docx.Document(io.BytesIO(doc_bytes))
    doc_text = " ".join(p.text for p in d.paragraphs) + " " + " ".join(
        c.text for t in d.tables for r in t.rows for c in r.cells
    )
    assert "KANAGAVALLI K" not in doc_text
    assert "21.747" not in doc_text
    assert "Custom Clinic" in doc_text
    assert "care@custom.test" in doc_text


def test_xss_escaped_in_rendered_html():
    payload = {
        "metadata": {"patient_name": "<script>alert(1)</script>", "gender": "MALE"},
        "tests": [{"category": "TEST", "parameter": "<img src=x onerror=alert(2)>", "value": "10", "unit": "g/dL", "ref_range": "5-15", "flag": "NORMAL"}],
    }
    html = export_service.render_zylk_report_html(payload)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<img src=x onerror=alert(2)>" not in html
