import csv
import io
import json
import os
import re
import sqlite3
import uuid
import zipfile
from pathlib import Path

import bcrypt
import pytest

import db as db_module
import question_images
from db import get_db, utcnow
from routes.admin import IMAGE_IMPORT_COLUMNS, IMPORT_COLUMNS, LEGACY_IMPORT_COLUMNS

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
PNG2 = b"\x89PNG\r\n\x1a\n" + b"\x01" * 32
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
HASH = bcrypt.hashpw(b"unused-password", bcrypt.gensalt(rounds=4)).decode()
KINDS = ["mcq", "sata", "ordered", "fill_blank", "hotspot"]
LIBRARY = "/admin/questions/image-library"


def _login(app, client, role="student", track="teas7"):
    token = uuid.uuid4().hex
    with app.app_context():
        db = get_db()
        user_id = db.execute(
            """INSERT INTO users (email,password_hash,role,primary_track,active_session_token,is_active,created_at)
               VALUES (?,?,?,?,?,1,?)""", (token + "@example.test", HASH, role, track, token, utcnow())).lastrowid
        db.commit()
    with client.session_transaction() as session:
        session.update(user_id=user_id, session_token=token, role=role)
    return user_id


@pytest.fixture
def admin(app):
    client = app.test_client()
    _login(app, client, "admin")
    return client


def _sql(app, query, params=()):
    with app.app_context():
        db = get_db()
        rows = [dict(row) for row in db.execute(query, params).fetchall()]
        db.commit()
        return rows


def _files(app):
    root = Path(app.config["UPLOAD_DIR"])
    return sorted(p.name for p in root.iterdir() if p.is_file()) if root.exists() else []


def _post(client, url, data):
    return client.post(url, data=data, content_type="multipart/form-data")


def _form(kind="mcq", **extra):
    data = {
        "track": "teas7", "subject": "Reading", "question_type": kind, "stem": "Look at the figure.",
        "difficulty": "medium", "qa_status": "published", "option_key": ["A", "B"],
        "option_text": ["One", "Two"], "option_rationale": ["", ""], "correct_options": ["A"],
        "correct_order": ["1", "2"], "accepted_text_answers": "water", "numeric_value": "4",
        "hotspot_x": "10", "hotspot_y": "10", "hotspot_width": "20", "hotspot_height": "20",
        "rationale_steps": "Because.", "distractor_notes_json": "{}",
    }
    data.update(extra)
    return data


def _create(admin, kind="mcq", **extra):
    field = "hotspot_image" if kind == "hotspot" else "question_image"
    data = _form(kind, image_alt="Alt for " + kind, image_caption="Caption for " + kind, **extra)
    data[field] = (io.BytesIO(PNG), "figure.png")
    response = _post(admin, "/admin/questions/new", data)
    assert response.status_code == 302, response.get_data(as_text=True)
    return int(re.search(r"/questions/(\d+)/", response.headers["Location"]).group(1))


def _passage(app, admin, body="Passage body."):
    response = _post(admin, "/admin/passages/new", {
        "track": "teas7", "subject": "Reading", "title": "Chart", "body_html": body,
        "passage_image": (io.BytesIO(PNG2), "chart.png"), "image_alt": "Passage alt", "image_caption": "Passage caption"})
    assert response.status_code == 302
    return _sql(app, "SELECT * FROM passages ORDER BY id DESC LIMIT 1")[0]


def _exam(app, qids, sections=1):
    with app.app_context():
        db = get_db()
        exam_id = db.execute(
            """INSERT INTO exams (track,subject,slug,title,exam_kind,duration_minutes,allow_section_backtrack,
               is_free,is_published,created_at,updated_at) VALUES ('teas7','Reading',?,'Exam','free_sample',30,0,1,1,?,?)""",
            (uuid.uuid4().hex, utcnow(), utcnow())).lastrowid
        ids = [db.execute("""INSERT INTO exam_sections (exam_id,title,subject,section_order,duration_minutes)
                             VALUES (?,'Part','Reading',?,10)""", (exam_id, n)).lastrowid for n in range(1, sections + 1)]
        for n, qid in enumerate(qids):
            db.execute("INSERT INTO exam_questions (exam_id,section_id,question_id,question_order) VALUES (?,?,?,?)",
                       (exam_id, ids[n % sections], qid, n + 1))
        db.commit()
        return exam_id


def _start(client, exam_id, mode="timed"):
    return client.post("/student/exams/{}/start".format(exam_id), data={"acknowledged": "1", "mode": mode}).headers["Location"]


def _image_urls(page):
    return sorted(set(re.findall(r'src="(/student/[^"]+)"', page)))


def _due(app, user_id, qid):
    _sql(app, """INSERT INTO missed_queue (user_id,question_id,track,subject,next_review_at)
                 VALUES (?,?,'teas7','Reading','2000-01-01T00:00:00+00:00')""", (user_id, qid))


# Migration

def test_migration_is_additive_and_idempotent(tmp_path):
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.executescript(db_module.SCHEMA_SQL)
    conn.execute("DROP TABLE image_library")
    conn.execute("INSERT INTO passages (track,subject,title,body_html,created_at) VALUES ('teas7','Reading','Old','Body','now')")
    conn.execute("""INSERT INTO questions (track,subject,question_type,stem_html,passage_id,image_path,created_at,updated_at)
                    VALUES ('teas7','Reading','hotspot','Old stem',1,'/var/data/uploads/x.png','now','now')""")
    conn.commit()
    before = {t: [r[1] for r in conn.execute("PRAGMA table_info(%s)" % t)] for t in ("questions", "passages")}
    conn.close()

    class App:
        config = {"DATABASE": path, "FLASK_ENV": "development"}

    db_module.init_db(App)
    db_module.init_db(App)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    assert db_module.apply_migrations(conn) == []
    for table, added in (("questions", ["image_caption", "image_alt"]), ("passages", ["image_path", "image_caption", "image_alt"])):
        assert [r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)] == before[table] + added
    question = conn.execute("SELECT * FROM questions").fetchone()
    assert (question["stem_html"], question["image_path"], question["image_alt"]) == ("Old stem", "/var/data/uploads/x.png", None)
    assert conn.execute("SELECT body_html,image_path FROM passages").fetchone()[:] == ("Body", None)
    assert conn.execute("SELECT COUNT(*) FROM image_library").fetchone()[0] == 0
    conn.close()


# Editor

@pytest.mark.parametrize("kind", KINDS)
def test_editor_upload_for_each_type(app, admin, kind):
    qid = _create(admin, kind)
    row = _sql(app, "SELECT * FROM questions WHERE id=?", (qid,))[0]
    assert (row["image_alt"], row["image_caption"]) == ("Alt for " + kind, "Caption for " + kind)
    assert re.fullmatch(r"[0-9a-f]{32}\.png", os.path.basename(row["image_path"]))
    page = admin.get("/admin/questions/{}/edit".format(qid)).get_data(as_text=True)
    assert "data-image-fields" in page and 'name="image_alt"' in page and 'name="image_caption"' in page
    assert 'name="remove_image"' in page and os.path.basename(row["image_path"]) in page
    clone = admin.post("/admin/questions/{}/duplicate".format(qid)).headers["Location"]
    clone_id = int(re.search(r"/questions/(\d+)/", clone).group(1))
    assert _sql(app, "SELECT image_alt FROM questions WHERE id=?", (clone_id,))[0]["image_alt"] == "Alt for " + kind


def test_editor_replace_and_remove(app, admin):
    qid = _create(admin)
    url = "/admin/questions/{}/edit".format(qid)
    first = _files(app)
    assert _post(admin, url, _form(question_image=(io.BytesIO(PNG2), "b.png"), image_alt="New")).status_code == 302
    assert len(_files(app)) == 1 and _files(app) != first
    assert _post(admin, url, _form(remove_image="1", image_alt="New")).status_code == 302
    row = _sql(app, "SELECT image_path,image_alt,image_caption FROM questions WHERE id=?", (qid,))[0]
    assert row == {"image_path": None, "image_alt": None, "image_caption": None} and _files(app) == []


def test_alt_text_required(app, admin):
    response = _post(admin, "/admin/questions/new", _form(question_image=(io.BytesIO(PNG), "a.png"), image_alt="  "))
    assert response.status_code == 200 and "Alt text is required" in response.get_data(as_text=True)
    response = _post(admin, "/admin/passages/new", {"track": "teas7", "subject": "Reading", "title": "T",
                                                    "passage_image": (io.BytesIO(PNG), "a.png")})
    assert "Alt text is required" in response.get_data(as_text=True)
    assert _files(app) == [] and not _sql(app, "SELECT id FROM questions") and not _sql(app, "SELECT id FROM passages")
    # Hotspots keep working without alt text.
    assert _post(admin, "/admin/questions/new", _form("hotspot", hotspot_image=(io.BytesIO(PNG), "a.png"))).status_code == 302


@pytest.mark.parametrize("name,data", [("a.svg", SVG), ("a.png", SVG), ("a.html", PNG), ("a.svg", PNG), ("noext", PNG)])
def test_editor_rejects_bad_files(app, admin, name, data):
    response = _post(admin, "/admin/questions/new", _form(question_image=(io.BytesIO(data), name), image_alt="x"))
    assert "Unsupported image type" in response.get_data(as_text=True) and _files(app) == []


def test_passage_editor_upload_and_remove(app, admin):
    passage = _passage(app, admin)
    url = "/admin/passages/{}/edit".format(passage["id"])
    page = admin.get(url).get_data(as_text=True)
    assert 'enctype="multipart/form-data"' in page and os.path.basename(passage["image_path"]) in page
    base = {"track": "teas7", "subject": "Reading", "title": "Chart"}
    assert _post(admin, url, dict(base)).status_code == 302
    assert _sql(app, "SELECT image_alt FROM passages")[0]["image_alt"] == "Passage alt"
    assert _post(admin, url, dict(base, remove_image="1")).status_code == 302
    assert _sql(app, "SELECT image_path,image_alt FROM passages")[0] == {"image_path": None, "image_alt": None}
    assert _files(app) == []


def test_csrf_and_roles(app, admin):
    student = app.test_client()
    assert student.get(LIBRARY).status_code == 401
    _login(app, student)
    assert student.get(LIBRARY).status_code == 403
    assert _post(student, LIBRARY, {"images": (io.BytesIO(PNG), "a.png")}).status_code == 403
    examiner = app.test_client()
    _login(app, examiner, "examiner")
    assert examiner.get(LIBRARY).status_code == 200
    app.config["WTF_CSRF_ENABLED"] = True
    assert _post(admin, LIBRARY, {"images": (io.BytesIO(PNG), "a.png")}).status_code == 400
    assert _post(admin, "/admin/passages/new", {"track": "teas7", "subject": "Reading", "title": "T",
                                                "passage_image": (io.BytesIO(PNG), "a.png"), "image_alt": "x"}).status_code == 400
    assert _files(app) == []


# Bulk upload

def _zip(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries:
            archive.writestr(name, data)
    buffer.seek(0)
    return buffer


def test_bulk_upload_files(app, admin):
    page = _post(admin, LIBRARY, {"images": [
        (io.BytesIO(PNG), "Heart Diagram.png"), (io.BytesIO(PNG2), "lung.png"),
        (io.BytesIO(SVG), "bad.svg"), (io.BytesIO(b"not an image"), "fake.png"),
        (io.BytesIO(PNG + b"0" * (5 * 1024 * 1024)), "huge.png"),
    ]}).get_data(as_text=True)
    assert "2 image(s) ready" in page and "3 file(s) rejected" in page
    rows = _sql(app, "SELECT * FROM image_library ORDER BY id")
    assert [r["original_name"] for r in rows] == ["Heart Diagram.png", "lung.png"]
    for row in rows:
        assert re.fullmatch(r"[0-9a-f]{32}\.png", row["stored_name"]) and row["stored_name"] in page
    assert "Heart Diagram.png" in admin.get(LIBRARY + "/list.csv").get_data(as_text=True)
    again = _post(admin, LIBRARY, {"images": [(io.BytesIO(PNG), "heart diagram.png"), (io.BytesIO(PNG), "lung.png")]})
    text = again.get_data(as_text=True)
    assert "already uploaded" in text and "different image" in text and len(_files(app)) == 2
    admin.post("{}/{}/delete".format(LIBRARY, rows[0]["id"]))
    assert _files(app) == [rows[1]["stored_name"]]


def test_bulk_upload_zip(app, admin):
    archive = _zip([("figs/a.png", PNG), ("b.txt", b"hi"), ("c.png", b"nope"), ("__MACOSX/._a.png", b"x")])
    page = _post(admin, LIBRARY, {"images": (archive, "set.zip")}).get_data(as_text=True)
    assert "1 image(s) ready" in page and "2 file(s) rejected" in page
    assert [r["original_name"] for r in _sql(app, "SELECT original_name FROM image_library")] == ["a.png"]
    assert "not a valid zip" in _post(admin, LIBRARY, {"images": (io.BytesIO(b"zzz"), "x.zip")}).get_data(as_text=True)


@pytest.mark.parametrize("evil", ["../evil.png", "a/../../evil.png", "/tmp/evil.png", "..\\evil.png", "C:/evil.png"])
def test_zip_slip_rejected(app, admin, tmp_path, evil):
    page = _post(admin, LIBRARY, {"images": (_zip([("ok.png", PNG), (evil, PNG)]), "set.zip")}).get_data(as_text=True)
    assert "unsafe path" in page and _files(app) == [] and not (tmp_path / "evil.png").exists()


def test_bulk_limits(app, admin, monkeypatch):
    monkeypatch.setattr(question_images, "MAX_BULK_FILES", 1)
    page = _post(admin, LIBRARY, {"images": [(io.BytesIO(PNG), "a.png"), (io.BytesIO(PNG2), "b.png")]}).get_data(as_text=True)
    assert "Too many images" in page and len(_files(app)) == 1
    app.config["MAX_CONTENT_LENGTH"] = 1000
    assert _post(admin, LIBRARY, {"images": (io.BytesIO(PNG + b"0" * 2000), "c.png")}).status_code == 413


# CSV import

def _csv(columns, rows):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        base = {"track": "teas7", "subject": "Reading", "question_type": "mcq", "stem": "Stem " + uuid.uuid4().hex,
                "options": "One|Two", "correct_answer": "A"}
        base.update(row)
        writer.writerow(base)
    return out.getvalue().encode()


def _preview(admin, columns, rows):
    return _post(admin, "/admin/questions/import", {"action": "preview", "csv_file": (io.BytesIO(_csv(columns, rows)), "q.csv")}).get_data(as_text=True)


def _confirm(admin):
    assert admin.post("/admin/questions/import", data={"action": "confirm"}).status_code == 302


FULL = IMPORT_COLUMNS + IMAGE_IMPORT_COLUMNS


@pytest.mark.parametrize("columns", [IMPORT_COLUMNS, LEGACY_IMPORT_COLUMNS, FULL])
def test_csv_without_images(app, admin, columns):
    _preview(admin, columns, [{}])
    _confirm(admin)
    assert _sql(app, "SELECT image_path,image_alt FROM questions") == [{"image_path": None, "image_alt": None}]


def test_csv_template_and_help(admin):
    header = admin.get("/admin/questions/import/template").get_data(as_text=True).strip().split(",")
    assert header == FULL and len(header) == 29
    assert "passage_image_alt" in admin.get("/admin/questions/import").get_data(as_text=True)


def test_csv_with_images(app, admin):
    _post(admin, LIBRARY, {"images": [(io.BytesIO(PNG), "heart.png"), (io.BytesIO(PNG2), "chart.png")]})
    stored = {r["original_name"]: r["stored_name"] for r in _sql(app, "SELECT * FROM image_library")}
    _preview(admin, FULL, [
        {"stem": "First", "image": "heart.png", "image_alt": "Heart", "image_caption": "Fig 1", "passage_key": "P1",
         "passage_title": "P", "passage_body": "Body", "passage_image": stored["chart.png"],
         "passage_image_alt": "Chart", "passage_image_caption": "Fig 2"},
        {"stem": "Second", "passage_key": "P1"},
        {"stem": "Third", "question_type": "hotspot", "options": "", "correct_answer": "", "image": "heart.png",
         "hotspot_meta_json": json.dumps({"x": 1, "y": 1, "width": 5, "height": 5})},
    ])
    _confirm(admin)
    rows = _sql(app, "SELECT * FROM questions ORDER BY id")
    assert os.path.basename(rows[0]["image_path"]) == stored["heart.png"]
    assert (rows[0]["image_alt"], rows[0]["image_caption"], rows[1]["image_path"]) == ("Heart", "Fig 1", None)
    assert os.path.basename(rows[2]["image_path"]) == stored["heart.png"]
    passage = _sql(app, "SELECT * FROM passages")[0]
    assert os.path.basename(passage["image_path"]) == stored["chart.png"]
    assert (passage["image_alt"], passage["image_caption"]) == ("Chart", "Fig 2")
    assert rows[0]["passage_id"] == rows[1]["passage_id"] == passage["id"]
    # Removing it from a question keeps the library file.
    _post(admin, "/admin/questions/{}/edit".format(rows[0]["id"]), _form(remove_image="1"))
    assert stored["heart.png"] in _files(app)
    assert "already has a different image" in _preview(admin, FULL, [{"passage_key": "P1", "passage_image": "heart.png", "passage_image_alt": "x"}])


@pytest.mark.parametrize("row,message", [
    ({"image": "missing.png", "image_alt": "x"}, "was not found"),
    ({"image": "../test.db", "image_alt": "x"}, "was not found"),
    ({"image": "ok.png"}, "image_alt is required"),
    ({"image_alt": "x"}, "need a file"),
    ({"passage_image": "ok.png", "passage_image_alt": "x"}, "needs a passage_key"),
    ({"passage_key": "P", "passage_image": "nope.png", "passage_image_alt": "x"}, "was not found"),
    ({"passage_key": "P", "passage_image": "ok.png"}, "passage_image_alt is required"),
])
def test_csv_image_errors(app, admin, row, message):
    _post(admin, LIBRARY, {"images": (io.BytesIO(PNG), "ok.png")})
    assert message in _preview(admin, FULL, [row])
    admin.post("/admin/questions/import", data={"action": "confirm"})
    assert not _sql(app, "SELECT id FROM questions")


def test_csv_rejects_unknown_extra_column(admin):
    assert "CSV must use" in _preview(admin, IMPORT_COLUMNS + ["picture"], [{}])


# Student display and authorization

@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("mode", ["tutor", "timed"])
def test_student_pages_render_image(app, admin, client, kind, mode):
    qid = _create(admin, kind)
    user_id = _login(app, client)
    url = _start(client, _exam(app, [qid]), mode)
    page = client.get(url).get_data(as_text=True)
    assert 'alt="Alt for {}"'.format(kind) in page or 'alt="Alt for {} '.format(kind) in page
    assert "Caption for " + kind in page
    if kind == "hotspot":
        assert "data-hotspot" in page and "data-figure-open" not in page
    else:
        assert 'loading="lazy"' in page and "data-figure-open" in page
    (src,) = _image_urls(page)
    response = client.get(src)
    assert response.status_code == 200 and response.mimetype == "image/png" and response.data == PNG
    assert "private" in response.headers["Cache-Control"]
    if mode == "tutor":
        answer = {"mcq": "A", "sata": ["A"], "ordered": ["A", "B"], "fill_blank": "water", "hotspot": {"x": 15, "y": 15}}[kind]
        assert client.post(url + "/answer", json={"question_id": qid, "answer": answer}).status_code == 200
        assert client.post(url + "/check", json={"question_id": qid}).status_code == 200
    client.post(url + "/submit")
    result = client.get(url + "/result").get_data(as_text=True)
    assert src in result and "Caption for " + kind in result
    _due(app, user_id, qid)
    review = client.get("/student/missed/review").get_data(as_text=True)
    assert 'alt="Alt for {}"'.format(kind) in review and "Caption for " + kind in review
    (review_src,) = _image_urls(review)
    assert client.get(review_src).status_code == 200


@pytest.mark.parametrize("body", ["Passage body.", ""])
def test_student_pages_render_passage_image(app, admin, client, body):
    passage = _passage(app, admin, body)
    qid = _create(admin, passage_id=str(passage["id"]))
    user_id = _login(app, client)
    url = _start(client, _exam(app, [qid]))
    page = client.get(url).get_data(as_text=True)
    template = re.search(r"<template data-passage-template.*?</template>", page, re.S).group(0)
    assert 'alt="Passage alt"' in template and "Passage caption" in template and "data-passage-pane" in page
    client.post(url + "/submit")
    assert 'alt="Passage alt"' in client.get(url + "/result").get_data(as_text=True)
    _due(app, user_id, qid)
    review = client.get("/student/missed/review").get_data(as_text=True)
    assert 'alt="Passage alt"' in review
    assert all(client.get(src).status_code == 200 for src in _image_urls(review))


def test_image_text_is_escaped(app, admin, client):
    qid = _create(admin)
    _sql(app, "UPDATE questions SET image_alt=?,image_caption=? WHERE id=?", ('"><script>x</script>', "<b>c</b>", qid))
    _login(app, client)
    page = client.get(_start(client, _exam(app, [qid]))).get_data(as_text=True)
    assert "<script>x" not in page and "<b>c</b>" not in page


def test_image_authorization(app, admin, client):
    passage = _passage(app, admin)
    qid = _create(admin, passage_id=str(passage["id"]))
    later = _create(admin, passage_id=str(passage["id"]))
    outside = _create(admin, passage_id=str(passage["id"]))
    user_id = _login(app, client)
    url = _start(client, _exam(app, [qid, later], sections=2))
    urls = _image_urls(client.get(url).get_data(as_text=True))
    assert len(urls) == 2
    other, anonymous, wrong_track = app.test_client(), app.test_client(), app.test_client()
    _login(app, other)
    _login(app, wrong_track, track="hesi_a2")
    names = {r["id"]: os.path.basename(r["image_path"]) for r in _sql(app, "SELECT id,image_path FROM questions")}
    for src in urls:
        assert client.get(src).status_code == 200
        assert anonymous.get(src).status_code == 401
        assert other.get(src).status_code == 404
        assert wrong_track.get(src).status_code == 404
        assert client.get(src.rsplit("/", 1)[0] + "/../test.db").status_code == 404
        assert client.get(src.rsplit("/", 1)[0] + "/other.png").status_code == 404
    pname = os.path.basename(passage["image_path"])
    assert client.get("{}/question-image/{}/{}".format(url, later, names[later])).status_code == 403
    assert client.get("{}/passage-image/{}/{}".format(url, later, pname)).status_code == 403
    assert client.get("{}/question-image/{}/{}".format(url, outside, names[outside])).status_code == 404
    assert client.get("{}/passage-image/{}/{}".format(url, outside, pname)).status_code == 404
    assert client.get("/admin/questions/images/" + pname).status_code == 403
    assert anonymous.get("/uploads/" + pname).status_code == 404
    assert admin.get("/admin/questions/images/").status_code == 404
    _due(app, user_id, qid)
    for src in _image_urls(client.get("/student/missed/review").get_data(as_text=True)):
        assert other.get(src).status_code == 404 and anonymous.get(src).status_code == 401


def test_legacy_leftover_image_stays_hidden(app, admin, client):
    qid = _create(admin)
    _sql(app, "UPDATE questions SET image_alt=NULL WHERE id=?", (qid,))
    _login(app, client)
    assert _image_urls(client.get(_start(client, _exam(app, [qid]))).get_data(as_text=True)) == []
