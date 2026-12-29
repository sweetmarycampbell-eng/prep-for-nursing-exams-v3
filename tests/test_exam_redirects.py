import uuid

import bcrypt
import pyotp
import pytest

from db import get_db, utcnow
from exam_redirects import safe_exam_next, safe_internal_path

PASSWORD = "student-pass-123"
PASSWORD_HASH = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(rounds=4)).decode()

BAD_TARGETS = [
    "", "https://evil.com", "http://localhost/student/exams/1", "//evil.com", "///evil.com",
    "/\\evil.com", "\\\\evil.com", "javascript:alert(1)", "/%2Fevil.com", "/%5Cevil.com",
    "/\t/evil.com", " /student/exams/1", "/student/exams/1\n", "student/exams/1",
]


def _exam(app, subject="Science", track="teas7", free=1, published=1):
    with app.app_context():
        db = get_db()
        exam_id = db.execute(
            """INSERT INTO exams (track,subject,slug,title,exam_kind,duration_minutes,is_free,is_published,created_at,updated_at)
               VALUES (?,?,?,?,?,30,?,?,?,?)""",
            (track, subject, uuid.uuid4().hex, subject + " test", "free_sample" if free else "practice_ladder",
             free, published, utcnow(), utcnow()),
        ).lastrowid
        db.commit()
        return exam_id


def _user(app, track="teas7", role="student", totp=None):
    with app.app_context():
        db = get_db()
        db.execute(
            """INSERT INTO users (email,password_hash,role,primary_track,totp_secret,totp_enabled,is_active,created_at)
               VALUES ('s@example.com',?,?,?,?,?,1,?)""",
            (PASSWORD_HASH, role, track, totp, 1 if totp else 0, utcnow()),
        )
        db.commit()


def _register(client, target, track="teas7", confirm=PASSWORD):
    return client.post("/register", data={
        "email": "new@example.com", "password": PASSWORD, "password_confirm": confirm, "track": track, "next": target,
    })


def _login(client, target):
    return client.post("/login", data={"email": "s@example.com", "password": PASSWORD, "next": target})


@pytest.mark.parametrize("target", BAD_TARGETS)
def test_unsafe_targets_rejected(app, target):
    _exam(app)
    assert safe_internal_path(target) == ""
    with app.app_context():
        assert safe_exam_next(target) == ""


def test_only_published_free_exam_paths_allowed(app):
    free = _exam(app)
    paid = _exam(app, free=0)
    draft = _exam(app, published=0)
    good = "/student/exams/{}".format(free)
    with app.app_context():
        assert safe_exam_next(good) == good
        assert safe_exam_next(good, "hesi_a2") == ""
        for target in ["/student/exams/{}".format(paid), "/student/exams/{}".format(draft), "/student/exams/999",
                       good + "/start", good + "?x=1", "/admin", "/pricing"]:
            assert safe_exam_next(target) == ""


def test_register_redirects_to_exam_and_free_user_can_start(app, client):
    exam_id = _exam(app)
    target = "/student/exams/{}".format(exam_id)
    hidden = '<input type="hidden" name="next" value="{}">'.format(target)
    page = client.get("/register?track=teas7&next=" + target).get_data(as_text=True)
    assert hidden in page
    assert 'href="/login?track=teas7&amp;next=' in page
    assert hidden in _register(client, target, confirm="mismatch-123").get_data(as_text=True)

    response = _register(client, target)
    assert response.headers["Location"] == target
    assert client.get(target).status_code == 200
    started = client.post(target + "/start", data={"acknowledged": "1", "mode": "timed"})
    assert started.headers["Location"].startswith("/student/attempts/")


@pytest.mark.parametrize("target,track", [("//evil.com", "teas7"), ("/student/exams/1", "hesi_a2")])
def test_register_falls_back_to_dashboard(app, client, target, track):
    assert _exam(app) == 1
    assert _register(client, target, track=track).headers["Location"] == "/student"


def test_login_redirects_to_exam(app, client):
    target = "/student/exams/{}".format(_exam(app))
    _user(app)
    page = client.get("/login?track=teas7&next=" + target).get_data(as_text=True)
    assert 'name="next" value="{}"'.format(target) in page
    assert 'href="/register?track=teas7&amp;next=' in page
    assert _login(client, target).headers["Location"] == target
    assert client.get(target).status_code == 200


def test_login_falls_back(app, client):
    target = "/student/exams/{}".format(_exam(app))
    _user(app, track="hesi_a2")
    for value in [target, "/\\evil.com", "//evil.com", "javascript:alert(1)"]:
        assert _login(client, value).headers["Location"] == "/student"


def test_two_factor_login_keeps_exam(app, client):
    target = "/student/exams/{}".format(_exam(app))
    secret = pyotp.random_base32()
    _user(app, totp=secret)
    assert _login(client, target).headers["Location"] == "/login/2fa"
    response = client.post("/login/2fa", data={"code": pyotp.TOTP(secret).now()})
    assert response.headers["Location"] == target


def test_cta_links(app, client):
    _exam(app, "Mathematics", free=0)
    _exam(app, "Mathematics", published=0)
    _exam(app, "Math", track="hesi_a2")
    sample = "/teas-7-practice-questions/math"
    assert 'class="button button--teas" href="/register?track=teas7"' in client.get(sample).get_data(as_text=True)

    exam_id = _exam(app, "Mathematics")
    for path in (sample, "/free-practice?track=teas7"):
        page = client.get(path).get_data(as_text=True)
        assert 'href="/register?track=teas7&amp;next=/student/exams/{}"'.format(exam_id) in page
        assert 'href="/login?track=teas7&amp;next=/student/exams/{}"'.format(exam_id) in page
    assert "next=" not in client.get("/teas-7-practice-questions/science").get_data(as_text=True)

    _user(app)
    _login(client, "")
    for path in (sample, "/free-practice?track=teas7"):
        assert 'href="/student/exams/{}"'.format(exam_id) in client.get(path).get_data(as_text=True)
