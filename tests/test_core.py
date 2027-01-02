import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from db import init_db
from grading import grade_question
from security import render_text, sanitize_html


TABLES = {
    "users", "passages", "questions", "options", "exams", "exam_sections",
    "exam_questions", "exam_attempts", "student_answers", "missed_queue",
    "question_flags", "support_messages", "payments", "announcements",
    "flashcards", "study_resources", "password_reset_tokens", "referrals",
    "student_reviews", "public_free_test_attempts", "public_diagnostic_leads",
    "public_free_practice_settings", "public_free_practice_exclusions",
    "public_free_test_statistics", "public_free_practice_maintenance",
}


def test_schema_tables_wal_foreign_keys(app):
    with app.app_context():
        init_db(app)
    conn = sqlite3.connect(app.config["DATABASE"])
    names = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    )}
    assert TABLES <= names
    assert len(TABLES) == 25
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 0
    conn.execute("PRAGMA foreign_keys=ON")
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    conn.close()


def test_design_file_has_nine_sections():
    root = Path(__file__).resolve().parent.parent
    design = root / "DESIGN.md"
    assert design.exists()
    text = design.read_text(encoding="utf-8")
    for number in range(1, 10):
        assert f"## {number}." in text
    assert "#0D9488" in text
    assert "#2563EB" in text
    assert "#0B1120" in text


def test_all_question_types_grade():
    assert grade_question("mcq", "B", "B")["is_correct"] is True
    assert grade_question("sata", ["A", "C"], ["C", "A"])["is_correct"] is True
    assert grade_question("sata", ["A"], ["A", "C"])["is_correct"] is False
    assert grade_question("fill_blank", "H₂O", ["H₂O", "water"])["is_correct"] is True
    assert grade_question("fill_blank", "25 °C", ["25°C"])["is_correct"] is True
    assert grade_question("ordered", ["A", "B", "C"], ["A", "B", "C"])["is_correct"] is True
    assert grade_question("ordered", ["C", "A"], ["A", "C"])["is_correct"] is False
    assert grade_question("hotspot", {"x": 35, "y": 45}, [{"x": 30, "y": 40, "width": 20, "height": 20}], tolerance=2)["is_correct"] is True
    assert grade_question("hotspot", [55, 55], [{"points": [[10, 10], [20, 10], [20, 20], [10, 20]]}])["is_correct"] is False
    result = grade_question("mcq", "A", "B", negative_marking_ratio=0.25, points=2)
    assert result["points_earned"] == -0.5
    assert grade_question("fill_blank", "2", ["2.0000001"], tolerance=1e-3)["is_correct"] is True


def test_render_text_utf8_and_sanitizes_html():
    source = "CO₃²⁻ + H₂O → HCO₃⁻\n\nValue: ½,  ≤  ≥  ≠  ≈  √  π  °  µ\n<script>alert(1)</script>"
    rendered = str(render_text(source))
    assert "<p>" in rendered
    assert "<br>" in rendered
    assert "CO₃²⁻" in rendered
    assert "→" in rendered
    assert "<script>" not in rendered
    assert "≤" in rendered
    assert "½" in rendered
    clean = sanitize_html("<p>H₂O × 2 − 1 ± √ π ° ⇌</p><script>bad</script>")
    assert "<p>" in clean
    assert "<script>" not in clean
    assert "H₂O" in clean
    assert "⇌" in clean


def test_production_secret_enforcement():
    code = (
        "import os\n"
        "os.environ['FLASK_ENV']='production'\n"
        "os.environ.pop('SECRET_KEY', None)\n"
        "import config\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode != 0
    assert "SECRET_KEY" in result.stderr


def test_weak_admin_password_is_rejected(app, monkeypatch):
    import db
    from db import WEAK_ADMIN_PASSWORDS
    assert "password123" in WEAK_ADMIN_PASSWORDS
    app.config["FLASK_ENV"] = "production"
    monkeypatch.setenv("ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("ADMIN_PASSWORD", "password123")
    monkeypatch.setenv("ADMIN_NAME", "Test Admin")
    with app.app_context():
        with sqlite3.connect(app.config["DATABASE"]) as conn:
            with pytest.raises(RuntimeError, match="too weak"):
                db.bootstrap_admin(app, conn)


def test_healthz(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.get_json()["status"] == "ok"
