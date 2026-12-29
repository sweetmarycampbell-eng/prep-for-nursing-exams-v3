"""Safe post-sign-in redirects into a chosen free exam."""
import re
from urllib.parse import unquote, urlsplit

from flask import session

from db import get_db

_EXAM_PATH = re.compile(r"/student/exams/([1-9][0-9]{0,9})")


def safe_internal_path(target):
    """Return target if it is a plain same-site path, otherwise ''."""
    if not isinstance(target, str) or not target or len(target) > 512:
        return ""
    decoded = unquote(target)
    for value in (target, decoded):
        if not value.startswith("/") or "//" in value or "\\" in value:
            return ""
        if any(ord(char) <= 32 or ord(char) == 127 for char in value):
            return ""
        try:
            parts = urlsplit(value)
        except ValueError:
            return ""
        if parts.scheme or parts.netloc:
            return ""
    return target


def exam_path(exam_id):
    return "/student/exams/{}".format(int(exam_id))


def _free_exam(target):
    match = _EXAM_PATH.fullmatch(safe_internal_path(target))
    if not match:
        return None
    return get_db().execute(
        "SELECT id, track FROM exams WHERE id=? AND is_free=1 AND is_published=1",
        (int(match.group(1)),),
    ).fetchone()


def safe_exam_next(target, track=None):
    """Return the path of a published free exam, or '' if target is not one."""
    exam = _free_exam(target)
    if not exam or (track is not None and exam["track"] != track):
        return ""
    return exam_path(exam["id"])


def is_exam_next(target):
    return unquote(target or "").lower().startswith("/student/exams")


def signed_in_track():
    """Track the signed-in user would open exams in, or None."""
    user_id = session.get("user_id")
    if not user_id:
        return None
    user = get_db().execute("SELECT * FROM users WHERE id=? AND is_active=1", (user_id,)).fetchone()
    if not user:
        return None
    from routes.student import TRACKS, _active_track_grants

    selected = session.get("active_student_track")
    if selected in TRACKS and set(TRACKS).issubset(_active_track_grants(user)):
        return selected
    return user["primary_track"]


def exam_entry_links(exam_id, track, active_track=None):
    """Sign-up and log-in links that lead to exam_id afterwards."""
    register = "/register?track={}".format(track)
    login = "/login?track={}".format(track)
    signed_in = bool(session.get("user_id"))
    if exam_id is None:
        return {"start": login if signed_in else register, "login": login}
    target = exam_path(exam_id)
    if signed_in:
        # A signed-in student on another track gets an explanation on the exam page.
        return {"start": target if active_track in ("teas7", "hesi_a2") or active_track == track else login, "login": login}
    return {"start": "{}&next={}".format(register, target), "login": "{}&next={}".format(login, target)}
