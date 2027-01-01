import csv
import io
import json
import re
import secrets
from pathlib import Path

import bcrypt
import pytest
from db import get_db, utcnow
from routes.admin import IMPORT_COLUMNS, LEGACY_IMPORT_COLUMNS, _import_stage_path


def _insert_user(app, email, role="admin", track="teas7"):
    token = secrets.token_urlsafe(24)
    with app.app_context():
        db = get_db()
        cursor = db.execute(
            """INSERT INTO users
               (email,password_hash,role,primary_track,active_session_token,created_at)
               VALUES (?,?,?,?,?,?)""",
            (
                email, bcrypt.hashpw(b"secure-admin-password", bcrypt.gensalt()).decode(),
                role, track, token, utcnow(),
            ),
        )
        db.commit()
        return cursor.lastrowid, token


def _as_user(client, user_id, token, role):
    with client.session_transaction() as browser_session:
        browser_session["user_id"] = user_id
        browser_session["session_token"] = token
        browser_session["role"] = role


def _admin_client(app, client, role="admin"):
    user_id, token = _insert_user(app, f"{role}-{secrets.token_hex(4)}@example.test", role)
    _as_user(client, user_id, token, role)
    return user_id


def _add_question(app, user_id, *, track="teas7", subject="Reading", stem="Read this sentence."):
    with app.app_context():
        db = get_db()
        now = utcnow()
        cursor = db.execute(
            """INSERT INTO questions
               (track,subject,question_type,stem_html,correct_answer_json,
                distractor_notes_json,difficulty,qa_status,created_by,created_at,updated_at)
               VALUES (?,?, 'mcq', ?, '["A"]', '{}','medium','draft',?,?,?)""",
            (track, subject, stem, user_id, now, now),
        )
        question_id = cursor.lastrowid
        db.execute(
            "INSERT INTO options(question_id,option_key,text_html,is_correct,sort_order) VALUES (?,?,?,?,?)",
            (question_id, "A", "Correct", 1, 0),
        )
        db.execute(
            "INSERT INTO options(question_id,option_key,text_html,is_correct,sort_order) VALUES (?,?,?,?,?)",
            (question_id, "B", "Distractor", 0, 1),
        )
        db.commit()
        return question_id


def _question_payload(kind="mcq", stem="A question"):
    payload = {
        "track": "teas7",
        "subject": "Reading",
        "question_type": kind,
        "stem": stem,
        "subtopic": "Main idea",
        "difficulty": "medium",
        "qa_status": "draft",
        "passage_id": "",
        "is_unscored_pretest": "0",
        "option_key": ["A", "B"],
        "option_text": ["First choice", "Second choice"],
        "option_rationale": ["Not supported", "Incorrect"],
        "correct_options": ["A"],
        "correct_order": ["1", "2"],
        "accepted_text_answers": "H₂O\nwater",
        "numeric_value": "",
        "numeric_tolerance": "",
        "hotspot_x": "10",
        "hotspot_y": "20",
        "hotspot_width": "30",
        "hotspot_height": "40",
        "rationale_concept": "Concept ÷ 2",
        "rationale_steps": "H₂O × 2 − √4 — x²",
        "distractor_notes_json": "{}",
        "mnemonic": "Remember π",
    }
    if kind == "sata":
        payload["correct_options"] = ["A", "B"]
    if kind == "ordered":
        payload["correct_options"] = []
        payload["correct_order"] = ["2", "1"]
    return payload


def _csv_content(headers, rows, bom=False):
    target = io.StringIO(newline="")
    writer = csv.DictWriter(target, fieldnames=headers, lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(rows)
    text = target.getvalue()
    return (("\ufeff" if bom else "") + text).encode("utf-8")


def _import_row(**values):
    row = {column: "" for column in IMPORT_COLUMNS}
    row.update({
        "track": "TEAS 7",
        "subject": "Reading",
        "question_type": "mcq",
        "stem": "Which option is supported?",
        "options": '[{"key":"A","text":"Supported"},{"key":"B","text":"Distractor"}]',
        "correct_answer": "A",
        "difficulty": "medium",
        "is_unscored_pretest": "false",
        "distractor_notes_json": '{"B":"Not supported"}',
        "passage_key": "R-P1",
        "passage_title": "Reading passage",
        "passage_body": "Body with H₂O and ÷.",
    })
    row.update(values)
    return row


def test_admin_and_examiner_rbac_and_portal_routes(app):
    admin = app.test_client()
    admin_id = _admin_client(app, admin)
    assert admin.get("/admin").status_code == 200
    for path in (
        "/admin/exams", "/admin/exams/new", "/admin/questions",
        "/admin/questions/new", "/admin/questions/import", "/admin/passages",
        "/admin/passages/new", "/admin/flags", "/admin/resources", "/admin/resources/new",
        "/admin/resources/flashcards/new", "/admin/users", "/admin/users/new-examiner",
        "/admin/users/1", "/admin/support", "/admin/reviews", "/admin/announcements",
        "/admin/announcements/new",
    ):
        response = admin.get(path)
        assert response.status_code == 200, (path, response.get_data(as_text=True)[:500])

    examiner = app.test_client()
    examiner_id = _admin_client(app, examiner, "examiner")
    for path in (
        "/examiner", "/admin/exams", "/admin/questions", "/admin/passages",
        "/admin/flags", "/admin/resources",
    ):
        assert examiner.get(path).status_code == 200, path
    for path in ("/admin", "/admin/users", "/admin/support", "/admin/reviews", "/admin/announcements"):
        assert examiner.get(path).status_code == 403, path

    student = app.test_client()
    student_id = _admin_client(app, student, "student")
    for path in ("/admin", "/admin/questions", "/admin/users", "/examiner"):
        assert student.get(path).status_code == 403, path
    assert admin_id and examiner_id and student_id


def test_exam_next_ladder_slug_blueprints_publish_assign_clone_and_safe_delete(app):
    client = app.test_client()
    author_id = _admin_client(app, client)
    suggestion = client.get(
        "/admin/exams/next-ladder?track=teas7&subject=Reading&exam_kind=practice_ladder"
    )
    assert suggestion.status_code == 200
    assert suggestion.json["next_ladder_order"] == 1
    assert suggestion.json["suggested_slug"] == "teas7-reading-practice-test-1"
    created = client.post(
        "/admin/exams/new",
        data={
            "track": "teas7", "subject": "__all__", "exam_kind": "full_simulation",
            "title": "Reading Test", "slug": "  My   Custom_EXAM!! ", "duration_minutes": "55",
            "pass_score_pct": "75", "negative_marking_ratio": "0",
        },
    )
    assert created.status_code == 302
    with app.app_context():
        db = get_db()
        exam = db.execute("SELECT * FROM exams").fetchone()
        assert exam["slug"] == "my-custom-exam"
        exam_id = exam["id"]
    detail = f"/admin/exams/{exam_id}"
    assert client.post(detail, data={"action": "load_blueprint", "preset": "teas7"}).status_code == 302
    with app.app_context():
        db = get_db()
        sections = db.execute("SELECT * FROM exam_sections WHERE exam_id=? ORDER BY section_order", (exam_id,)).fetchall()
        assert len(sections) == 4
        question_ids = [
            _add_question(app, author_id, subject=subject, stem=f"Assign {subject}")
            for subject in ("Reading", "Mathematics", "Science", "English & Language Usage")
        ]
    assert client.post(detail, data={"action": "assign_unassigned"}).status_code == 302
    with app.app_context():
        db = get_db()
        attached = db.execute(
            "SELECT COUNT(*) FROM exam_questions WHERE exam_id=?", (exam_id,)
        ).fetchone()[0]
        assert attached == 4
        assert db.execute(
            "SELECT COUNT(*) FROM exam_questions eq JOIN exam_sections s ON s.id=eq.section_id WHERE eq.exam_id=? AND s.subject='Reading'",
            (exam_id,),
        ).fetchone()[0] == 1
    assert client.post(detail, data={"action": "publish_all"}).status_code == 302
    with app.app_context():
        db = get_db()
        assert db.execute("SELECT is_published FROM exams WHERE id=?", (exam_id,)).fetchone()[0] == 1
        assert db.execute(
            "SELECT COUNT(*) FROM questions WHERE id IN (?,?,?,?) AND qa_status='published'",
            question_ids,
        ).fetchone()[0] == 4
    cloned = client.post(detail, data={"action": "clone"})
    assert cloned.status_code == 302
    cloned_id = int(cloned.headers["Location"].rsplit("/", 1)[1])
    with app.app_context():
        db = get_db()
        clone = db.execute("SELECT is_published,slug FROM exams WHERE id=?", (cloned_id,)).fetchone()
        assert clone["is_published"] == 0
        assert clone["slug"].endswith("-copy")
        db.execute(
            """INSERT INTO exam_attempts(user_id,exam_id,track,mode,status,started_at)
               VALUES (?,?, 'teas7','tutor','submitted',?)""",
            (author_id, exam_id, utcnow()),
        )
        db.commit()
    assert client.post(detail, data={"action": "delete_exam"}).status_code == 302
    with app.app_context():
        assert get_db().execute("SELECT id FROM exams WHERE id=?", (exam_id,)).fetchone()
    assert client.post(f"/admin/exams/{cloned_id}", data={"action": "delete_exam"}).status_code == 302
    with app.app_context():
        assert get_db().execute("SELECT id FROM exams WHERE id=?", (cloned_id,)).fetchone() is None


def test_hesi_and_single_subject_blueprint_presets(app):
    client = app.test_client()
    user_id = _admin_client(app, client)
    with app.app_context():
        db = get_db()
        now = utcnow()
        hesi_id = db.execute(
            """INSERT INTO exams(track,title,slug,exam_kind,created_by,created_at,updated_at)
               VALUES ('hesi_a2','HESI full','hesi-full','full_simulation',?,?,?)""",
            (user_id, now, now),
        ).lastrowid
        single_id = db.execute(
            """INSERT INTO exams(track,subject,title,slug,exam_kind,created_by,created_at,updated_at)
               VALUES ('hesi_a2','Math','HESI Math','hesi-math','subject_quiz',?,?,?)""",
            (user_id, now, now),
        ).lastrowid
        db.commit()
    assert client.post(
        f"/admin/exams/{hesi_id}",
        data={"action": "load_blueprint", "preset": "hesi_a2"},
    ).status_code == 302
    with app.app_context():
        db = get_db()
        hesi_subjects = [
            row["subject"] for row in db.execute(
                "SELECT subject FROM exam_sections WHERE exam_id=? ORDER BY section_order",
                (hesi_id,),
            ).fetchall()
        ]
        assert len(hesi_subjects) == 8
        assert hesi_subjects[0] == "Math"
        assert hesi_subjects[-1] == "Physics"
    assert client.post(
        f"/admin/exams/{single_id}",
        data={"action": "load_blueprint", "preset": "single", "subject": "Math"},
    ).status_code == 302
    with app.app_context():
        row = get_db().execute(
            "SELECT subject,duration_minutes FROM exam_sections WHERE exam_id=?",
            (single_id,),
        ).fetchone()
        assert tuple(row) == ("Math", 50)


def test_question_crud_all_types_utf8_sanitization_and_failed_new_form(app):
    client = app.test_client()
    user_id = _admin_client(app, client)
    made = {}
    for kind in ("mcq", "sata", "ordered", "fill_blank"):
        payload = _question_payload(kind, "H₂O ÷ 2 × 3 − √4 — x² <script>alert(1)</script>")
        response = client.post("/admin/questions/new", data=payload)
        assert response.status_code == 302, kind
        with app.app_context():
            row = get_db().execute(
                "SELECT id,stem_html,accepted_text_answers_json,correct_answer_json FROM questions ORDER BY id DESC LIMIT 1"
            ).fetchone()
            made[kind] = row["id"]
            if kind == "fill_blank":
                accepted = json.loads(row["accepted_text_answers_json"])
                assert accepted["answers"] == ["H₂O", "water"]
            if kind == "ordered":
                assert json.loads(row["correct_answer_json"]) == ["B", "A"]
            assert "<script>" not in row["stem_html"]
            assert all(symbol in row["stem_html"] for symbol in ("÷", "×", "−", "√", "H₂O", "x²", "—"))

    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
    hotspot_data = _question_payload("hotspot", "Select the region.")
    hotspot_data.update({
        "hotspot_image": (io.BytesIO(png), "target.png"),
        "hotspot_x": "10", "hotspot_y": "20", "hotspot_width": "30", "hotspot_height": "40",
    })
    response = client.post("/admin/questions/new", data=hotspot_data, content_type="multipart/form-data")
    assert response.status_code == 302
    with app.app_context():
        hotspot = get_db().execute(
            "SELECT id,image_path,hotspot_meta_json FROM questions ORDER BY id DESC LIMIT 1"
        ).fetchone()
        made["hotspot"] = hotspot["id"]
        assert json.loads(hotspot["hotspot_meta_json"]) == {"x": 10.0, "y": 20.0, "width": 30.0, "height": 40.0}
        assert Path(hotspot["image_path"]).is_file()

    invalid = _question_payload("hotspot", "Invalid target")
    invalid.update({"hotspot_x": "0", "hotspot_y": "0", "hotspot_width": "0", "hotspot_height": "0"})
    failed = client.post("/admin/questions/new", data=invalid)
    page = failed.get_data(as_text=True)
    assert failed.status_code == 200
    assert "Create question" in page
    assert "Duplicate / Clone Question" not in page
    assert "Delete question" not in page
    assert "/admin/questions/images/" not in page

    duplicated = client.post(f"/admin/questions/{made['mcq']}/duplicate")
    assert duplicated.status_code == 302
    with app.app_context():
        clone_id = int(duplicated.headers["Location"].rstrip("/").split("/")[-2])
        assert get_db().execute("SELECT qa_status FROM questions WHERE id=?", (clone_id,)).fetchone()[0] == "draft"
    assert client.post(
        f"/admin/questions/{made['mcq']}/status", data={"qa_status": "published"}
    ).status_code == 302
    with app.app_context():
        assert get_db().execute("SELECT qa_status FROM questions WHERE id=?", (made["mcq"],)).fetchone()[0] == "published"

    missing_image = Path(app.config["UPLOAD_DIR"]) / "deleted-image.png"
    with app.app_context():
        db = get_db()
        db.execute("UPDATE questions SET image_path=? WHERE id=?", (str(missing_image), made["hotspot"]))
        db.commit()
    broken = client.get(f"/admin/questions/{made['hotspot']}/edit").get_data(as_text=True)
    assert "/admin/questions/images/deleted-image.png" not in broken


def test_question_bulk_actions_safe_delete_and_csv_export(app):
    client = app.test_client()
    user_id = _admin_client(app, client)
    first = _add_question(app, user_id, stem="=1+1")
    second = _add_question(app, user_id, stem="Bulk question two")
    with app.app_context():
        db = get_db()
        now = utcnow()
        exam_id = db.execute(
            """INSERT INTO exams(track,subject,title,slug,exam_kind,created_at,updated_at,created_by)
               VALUES ('teas7','Reading','Bulk target','bulk-target','subject_quiz',?,?,?)""",
            (now, now, user_id),
        ).lastrowid
        db.commit()
    endpoint = "/admin/questions/bulk"
    base = {"question_ids": [str(first), str(second)]}
    for action in ("publish", "draft"):
        assert client.post(endpoint, data={**base, "action": action}).status_code == 302
    assert client.post(
        endpoint,
        data={**base, "action": "edit", "difficulty": "hard", "qa_status": "flagged", "subtopic": "Changed"},
    ).status_code == 302
    assert client.post(
        endpoint,
        data={**base, "action": "attach", "exam_id": str(exam_id), "section_id": ""},
    ).status_code == 302
    with app.app_context():
        db = get_db()
        assert db.execute("SELECT COUNT(*) FROM exam_questions WHERE exam_id=?", (exam_id,)).fetchone()[0] == 2
        assert db.execute("SELECT difficulty,subtopic,qa_status FROM questions WHERE id=?", (first,)).fetchone()[:] == ("hard", "Changed", "flagged")
    exported = client.get("/admin/questions/export.csv?track=teas7&subject=Reading")
    assert exported.status_code == 200
    assert "'=1+1" in exported.get_data(as_text=True)
    assert "Bulk question two" in exported.get_data(as_text=True)
    assert client.post(endpoint, data={**base, "action": "delete"}).status_code == 302
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM questions WHERE id IN (?,?)", (first, second)).fetchone()[0] == 2


def test_csv_import_dry_run_legacy_validation_dedup_and_auto_attach(app):
    client = app.test_client()
    user_id = _admin_client(app, client)
    with app.app_context():
        db = get_db()
        now = utcnow()
        exam_id = db.execute(
            """INSERT INTO exams(track,subject,title,slug,exam_kind,created_at,updated_at,created_by)
               VALUES ('teas7',NULL,'Import target','import-target','full_simulation',?,?,?)""",
            (now, now, user_id),
        ).lastrowid
        for order, subject in enumerate(("Reading", "Mathematics"), start=1):
            db.execute(
                """INSERT INTO exam_sections(exam_id,title,subject,section_order,duration_minutes)
                   VALUES (?,?,?,?,?)""",
                (exam_id, subject, subject, order, 45),
            )
        db.commit()
    first = _import_row(
        track="TEAS7", subject="English and Language Usage",
        stem="What is correct? H₂O ÷ 2", is_unscored_pretest="yes",
    )
    second = _import_row(stem="What is the central idea?")
    # Keep both rows in the same valid subject to share one passage key.
    first["subject"] = "Reading"
    before = None
    with app.app_context():
        before = get_db().execute("SELECT COUNT(*) FROM questions").fetchone()[0]
    csv_bytes = _csv_content(IMPORT_COLUMNS, [first, second], bom=True)
    preview = client.post(
        "/admin/questions/import",
        data={
            "action": "preview", "skip_duplicates": "1", "target_exam_id": str(exam_id),
            "csv_file": (io.BytesIO(csv_bytes), "questions.csv"),
        },
        content_type="multipart/form-data",
    )
    assert preview.status_code == 200
    assert "Dry-run preview" in preview.get_data(as_text=True)
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM questions").fetchone()[0] == before
    committed = client.post("/admin/questions/import", data={"action": "confirm"})
    assert committed.status_code == 302
    with app.app_context():
        db = get_db()
        imported = db.execute(
            "SELECT id,track,subject,qa_status,is_unscored_pretest,stem_html FROM questions WHERE stem_html='What is correct? H₂O ÷ 2'"
        ).fetchone()
        assert imported["track"] == "teas7"
        assert imported["subject"] == "Reading"
        assert imported["qa_status"] == "draft"
        assert imported["is_unscored_pretest"] == 1
        assert "H₂O ÷ 2" in imported["stem_html"]
        assert db.execute("SELECT COUNT(*) FROM passages WHERE passage_key='R-P1'").fetchone()[0] == 1
        assert db.execute(
            "SELECT COUNT(*) FROM questions WHERE passage_id=(SELECT id FROM passages WHERE passage_key='R-P1')"
        ).fetchone()[0] == 2
        link = db.execute(
            """SELECT s.subject FROM exam_questions eq
               JOIN exam_sections s ON s.id=eq.section_id WHERE eq.exam_id=? AND eq.question_id=?""",
            (exam_id, imported["id"]),
        ).fetchone()
        assert link["subject"] == "Reading"

    rejected = _import_row(
        stem="Reject general rationale", distractor_notes_json='{"general":"not allowed"}',
    )
    invalid = client.post(
        "/admin/questions/import",
        data={"action": "preview", "csv_file": (io.BytesIO(_csv_content(IMPORT_COLUMNS, [rejected])), "invalid.csv")},
        content_type="multipart/form-data",
    )
    assert invalid.status_code == 200
    assert "general" in invalid.get_data(as_text=True)
    assert "not allowed" in invalid.get_data(as_text=True)

    legacy_row = {column: "" for column in LEGACY_IMPORT_COLUMNS}
    legacy_row.update({
        "track": "HESI A2", "subject": "Math", "question_type": "fill_blank",
        "stem": "2 + 2 = ?", "accepted_text_answers": '["4"]',
        "rationale": "Add the values ÷ and ×.", "difficulty": "easy",
    })
    legacy = client.post(
        "/admin/questions/import",
        data={"action": "preview", "csv_file": (io.BytesIO(_csv_content(LEGACY_IMPORT_COLUMNS, [legacy_row], bom=True)), "legacy.csv")},
        content_type="multipart/form-data",
    )
    assert legacy.status_code == 200
    assert "2 + 2 = ?" in legacy.get_data(as_text=True)
    assert client.post("/admin/questions/import", data={"action": "confirm"}).status_code == 302
    with app.app_context():
        row = get_db().execute(
            "SELECT track,subject,rationale_steps,qa_status FROM questions WHERE stem_html='2 + 2 = ?'"
        ).fetchone()
        assert row["track"] == "hesi_a2"
        assert row["subject"] == "Math"
        assert "÷" in row["rationale_steps"]
        assert row["qa_status"] == "draft"


def test_csv_row_order_is_preserved_by_import_and_auto_attach(app):
    client = app.test_client()
    _admin_client(app, client)
    stems = ["Zulu source row", "Alpha source row", "Middle source row"]
    rows = [_import_row(stem=stem) for stem in stems]
    with app.app_context():
        db = get_db()
        now = utcnow()
        target_exam = db.execute(
            """INSERT INTO exams(track,subject,title,slug,exam_kind,created_at,updated_at)
               VALUES ('teas7','Reading','Direct import','direct-import','practice_ladder',?,?)""",
            (now, now),
        ).lastrowid
        auto_exam = db.execute(
            """INSERT INTO exams(track,subject,title,slug,exam_kind,created_at,updated_at)
               VALUES ('teas7','Reading','Auto attach','auto-attach','practice_ladder',?,?)""",
            (now, now),
        ).lastrowid
        db.commit()

    direct_preview = client.post(
        "/admin/questions/import",
        data={
            "action": "preview", "skip_duplicates": "0",
            "target_exam_id": str(target_exam),
            "csv_file": (io.BytesIO(_csv_content(IMPORT_COLUMNS, rows)), "direct.csv"),
        },
        content_type="multipart/form-data",
    )
    assert direct_preview.status_code == 200
    assert client.post("/admin/questions/import", data={"action": "confirm"}).status_code == 302
    with app.app_context():
        direct_order = [
            row["stem_html"] for row in get_db().execute(
                """SELECT q.stem_html FROM exam_questions eq
                   JOIN questions q ON q.id=eq.question_id
                   WHERE eq.exam_id=? ORDER BY eq.question_order""",
                (target_exam,),
            ).fetchall()
        ]
    assert direct_order == stems

    auto_stems = ["Zulu auto row", "Alpha auto row", "Middle auto row"]
    auto_rows = [_import_row(stem=stem) for stem in auto_stems]
    auto_preview = client.post(
        "/admin/questions/import",
        data={
            "action": "preview", "skip_duplicates": "0",
            "csv_file": (io.BytesIO(_csv_content(IMPORT_COLUMNS, auto_rows)), "auto.csv"),
        },
        content_type="multipart/form-data",
    )
    assert auto_preview.status_code == 200
    assert client.post("/admin/questions/import", data={"action": "confirm"}).status_code == 302
    assert client.post(
        f"/admin/exams/{auto_exam}", data={"action": "assign_unassigned"}
    ).status_code == 302
    with app.app_context():
        auto_order = [
            row["stem_html"] for row in get_db().execute(
                """SELECT q.stem_html FROM exam_questions eq
                   JOIN questions q ON q.id=eq.question_id
                   WHERE eq.exam_id=? ORDER BY eq.question_order""",
                (auto_exam,),
            ).fetchall()
        ]
    assert auto_order == auto_stems


def test_import_publish_immediately_skips_duplicates_and_validates_normalization(app):
    client = app.test_client()
    _admin_client(app, client)
    duplicate = _import_row(stem="Duplicate normalized stem")
    unique = _import_row(
        subject="English and Language Usage",
        stem="New ELU question",
    )
    with app.app_context():
        db = get_db()
        now = utcnow()
        db.execute(
            """INSERT INTO questions(track,subject,question_type,stem_html,created_at,updated_at)
               VALUES ('teas7','Reading','mcq','Duplicate normalized stem',?,?)""",
            (now, now),
        )
        db.commit()
    response = client.post(
        "/admin/questions/import",
        data={
            "action": "preview", "skip_duplicates": "1", "publish_immediately": "1",
            "csv_file": (io.BytesIO(_csv_content(IMPORT_COLUMNS, [duplicate, unique])), "filtered.csv"),
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 200
    assert "Duplicate skipped" in response.get_data(as_text=True)
    assert client.post("/admin/questions/import", data={"action": "confirm"}).status_code == 302
    with app.app_context():
        row = get_db().execute(
            "SELECT subject,qa_status FROM questions WHERE stem_html='New ELU question'"
        ).fetchone()
        assert row["subject"] == "English & Language Usage"
        assert row["qa_status"] == "published"
        assert get_db().execute(
            "SELECT COUNT(*) FROM questions WHERE stem_html='Duplicate normalized stem'"
        ).fetchone()[0] == 1


def test_import_discard_clears_staged_preview_with_csrf_and_shows_actions_twice(app):
    client = app.test_client()
    _admin_client(app, client)
    app.config["WTF_CSRF_ENABLED"] = True

    def csrf_token(response):
        match = re.search(
            r'name="csrf_token"\s+value="([^"]+)"',
            response.get_data(as_text=True),
        )
        assert match
        return match.group(1)

    initial = client.get("/admin/questions/import")
    preview = client.post(
        "/admin/questions/import",
        data={
            "csrf_token": csrf_token(initial),
            "action": "preview",
            "csv_file": (
                io.BytesIO(_csv_content(IMPORT_COLUMNS, [_import_row(stem="Discard this preview")])),
                "discard.csv",
            ),
        },
        content_type="multipart/form-data",
    )
    assert preview.status_code == 200
    html = preview.get_data(as_text=True)
    assert html.count("Confirm Import") == 2
    assert html.count("Discard preview") == 2
    assert html.index("Confirm Import") < html.index("<table")
    assert html.rindex("Confirm Import") > html.index("</table>")

    with client.session_transaction() as browser_session:
        stage_token = browser_session["admin_import_stage"]
        assert browser_session["admin_import_options"]
    with app.app_context():
        stage_path = _import_stage_path(stage_token)
    assert stage_path and Path(stage_path).is_file()

    discarded = client.post(
        "/admin/questions/import",
        data={"csrf_token": csrf_token(preview), "action": "discard"},
    )
    assert discarded.status_code == 302
    assert discarded.location.endswith("/admin/questions/import")
    with client.session_transaction() as browser_session:
        assert "admin_import_stage" not in browser_session
        assert "admin_import_options" not in browser_session
    assert not Path(stage_path).exists()

    fresh = client.get(discarded.location)
    fresh_html = fresh.get_data(as_text=True)
    assert fresh.status_code == 200
    assert "Dry-Run Preview" in fresh_html
    assert "Dry-run preview" not in fresh_html
    assert "Confirm Import" not in fresh_html
    assert "Discard preview" not in fresh_html


def test_import_normalizes_bare_numeric_accepted_text_answer(app):
    client = app.test_client()
    _admin_client(app, client)
    question = _import_row(
        question_type="fill_blank",
        stem="What is 30 plus 4?",
        options="",
        correct_answer="",
        accepted_text_answers="34",
        passage_key="",
        passage_title="",
        passage_body="",
        distractor_notes_json="{}",
    )
    preview = client.post(
        "/admin/questions/import",
        data={
            "action": "preview",
            "csv_file": (io.BytesIO(_csv_content(IMPORT_COLUMNS, [question])), "numeric-answer.csv"),
        },
        content_type="multipart/form-data",
    )
    assert preview.status_code == 200
    assert "Ready · Draft" in preview.get_data(as_text=True)
    committed = client.post("/admin/questions/import", data={"action": "confirm"})
    assert committed.status_code == 302
    with app.app_context():
        imported = get_db().execute(
            "SELECT accepted_text_answers_json FROM questions WHERE stem_html=?",
            ("What is 30 plus 4?",),
        ).fetchone()
        assert imported
        assert json.loads(imported["accepted_text_answers_json"])["answers"] == ["34"]


def test_question_flag_resolution_and_moderation_resources_crud(app):
    admin_client = app.test_client()
    admin_id = _admin_client(app, admin_client)
    student_id, token = _insert_user(app, "flag-student@example.test", "student")
    question_id = _add_question(app, admin_id)
    with app.app_context():
        db = get_db()
        flag_id = db.execute(
            """INSERT INTO question_flags(question_id,reported_by,reason,student_note,created_at)
               VALUES (?,?,?,?,?)""",
            (question_id, student_id, "Incorrect answer", "Please review", utcnow()),
        ).lastrowid
        db.execute(
            """INSERT INTO support_messages(name,email,subject,message,honeypot_triggered,status,created_at)
               VALUES ('Spam','spam@example.test','Spam','Ignore me',1,'new',?)""",
            (utcnow(),),
        )
        db.execute(
            """INSERT INTO student_reviews(user_id,track,display_name,rating,quote,source_context,status,created_at)
               VALUES (?,?,?,?,?,'manual','pending',?)""",
            (student_id, "teas7", "Reviewer", 5, "A real review", utcnow()),
        )
        review_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.commit()
    resolved = admin_client.post(
        f"/admin/flags/{flag_id}",
        data={"status": "resolved", "admin_resolution_note": "<script>bad</script>Resolved"},
    )
    assert resolved.status_code == 302
    with app.app_context():
        flag = get_db().execute("SELECT status,admin_resolution_note FROM question_flags WHERE id=?", (flag_id,)).fetchone()
        assert flag["status"] == "resolved"
        assert "<script>" not in flag["admin_resolution_note"]
    hidden_spam = admin_client.get("/admin/support")
    shown_spam = admin_client.get("/admin/support?show_spam=1")
    assert "Ignore me" not in hidden_spam.get_data(as_text=True)
    assert "Ignore me" in shown_spam.get_data(as_text=True)
    approved = admin_client.post(f"/admin/reviews/{review_id}", data={"action": "approve"})
    assert approved.status_code == 302
    with app.app_context():
        row = get_db().execute("SELECT status,approved_at FROM student_reviews WHERE id=?", (review_id,)).fetchone()
        assert row["status"] == "approved" and row["approved_at"]
    rejected = admin_client.post(f"/admin/reviews/{review_id}", data={"action": "reject"})
    assert rejected.status_code == 302
    with app.app_context():
        assert get_db().execute("SELECT status FROM student_reviews WHERE id=?", (review_id,)).fetchone()[0] == "rejected"


def test_passages_resources_announcements_and_user_management(app):
    client = app.test_client()
    admin_id = _admin_client(app, client)
    student_id, _ = _insert_user(app, "managed-student@example.test", "student")
    profile = client.get(f"/admin/users/{student_id}")
    assert profile.status_code == 200
    granted = client.post(
        f"/admin/users/{student_id}/access",
        data={"track": "hesi_a2", "action": "grant", "expires_at": "2027-01-31"},
    )
    assert granted.status_code == 302
    with app.app_context():
        access = json.loads(get_db().execute(
            "SELECT active_track_access_json FROM users WHERE id=?", (student_id,)
        ).fetchone()[0])
        assert access[0]["track"] == "hesi_a2"
        assert access[0]["expires_at"].startswith("2027-01-31")
    assert client.post(
        f"/admin/users/{student_id}/access",
        data={"track": "hesi_a2", "action": "revoke"},
    ).status_code == 302
    assert client.post(
        f"/admin/users/{student_id}/active", data={"is_active": "0"}
    ).status_code == 302
    with app.app_context():
        assert get_db().execute("SELECT is_active FROM users WHERE id=?", (student_id,)).fetchone()[0] == 0
    assert client.post(
        "/admin/users/new-examiner",
        data={
            "email": "new-examiner@example.test", "full_name": "Examiner",
            "password": "a-strong-staff-password",
        },
    ).status_code == 302
    with app.app_context():
        assert get_db().execute(
            "SELECT role FROM users WHERE email='new-examiner@example.test'"
        ).fetchone()[0] == "examiner"

    passage = client.post(
        "/admin/passages/new",
        data={
            "track": "teas7", "subject": "Reading", "title": "Shared passage",
            "passage_key": "PASSAGE-1", "body_html": "<p>Use H₂O.</p><script>bad</script>",
            "source_note": "Original",
        },
    )
    assert passage.status_code == 302
    with app.app_context():
        passage_row = get_db().execute(
            "SELECT id,body_html FROM passages WHERE passage_key='PASSAGE-1'"
        ).fetchone()
        assert "<script>" not in passage_row["body_html"]
        passage_id = passage_row["id"]
    resource = client.post(
        "/admin/resources/new",
        data={
            "track": "teas7", "subject": "Reading", "title": "Study guide",
            "resource_type": "article", "file_path": "/resources/guide.pdf",
            "is_free": "1", "is_published": "1",
        },
    )
    assert resource.status_code == 302
    flashcard = client.post(
        "/admin/resources/flashcards/new",
        data={
            "track": "teas7", "subject": "Reading", "subtopic": "Evidence",
            "front_html": "<p>Front</p>", "back_html": "<p>Back</p><script>bad</script>",
            "mnemonic": "Remember", "is_published": "1",
        },
    )
    assert flashcard.status_code == 302
    announcement = client.post(
        "/admin/announcements/new",
        data={
            "track": "all", "title": "Schedule update", "body_html": "<p>New schedule</p>",
            "is_active": "1",
        },
    )
    assert announcement.status_code == 302
    with app.app_context():
        db = get_db()
        assert db.execute("SELECT COUNT(*) FROM study_resources WHERE title='Study guide' AND is_published=1").fetchone()[0] == 1
        card = db.execute("SELECT back_html FROM flashcards WHERE subtopic='Evidence'").fetchone()
        assert card and "<script>" not in card["back_html"]
        assert db.execute("SELECT COUNT(*) FROM announcements WHERE title='Schedule update'").fetchone()[0] == 1
        assert db.execute("SELECT id FROM passages WHERE id=?", (passage_id,)).fetchone()
        assert db.execute("SELECT role FROM users WHERE id=?", (admin_id,)).fetchone()[0] == "admin"
