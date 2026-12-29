import csv
import io
import os
import re
import secrets
import uuid
from functools import wraps
from urllib.parse import urljoin, urlparse

import nh3
from flask import abort, g, request, session
from markupsafe import Markup, escape


ALLOWED_TAGS = {
    "p", "br", "strong", "em", "u", "s", "sub", "sup",
    "ul", "ol", "li", "blockquote", "code", "pre", "span",
    "table", "thead", "tbody", "tr", "th", "td",
}


def sanitize_html(raw):
    if raw is None:
        return ""
    text = str(raw)
    return nh3.clean(
        text,
        tags=ALLOWED_TAGS,
        attributes={"*": {"class", "title"}, "th": {"colspan", "rowspan"}, "td": {"colspan", "rowspan"}},
        strip_comments=True,
    )


def render_text(text):
    if text is None:
        return Markup("")
    source = str(text).replace("\r\n", "\n").replace("\r", "\n")
    parts = re.split(r"\n\s*\n+", source)
    rendered = []
    for part in parts:
        escaped = escape(part.strip())
        escaped = str(escaped).replace("\n", "<br>")
        rendered.append(f"<p>{escaped}</p>")
    return Markup("".join(rendered))


def is_safe_url(target):
    if not target:
        return False
    host_url = urlparse(request.host_url)
    redirect_url = urlparse(urljoin(request.host_url, target))
    return redirect_url.scheme in ("http", "https") and redirect_url.netloc == host_url.netloc


def csv_safe_cell(value):
    text = "" if value is None else str(value)
    if text.startswith(("=", "+", "-", "@", "\t", "\r")):
        text = "'" + text
    buf = io.StringIO()
    csv.writer(buf, quoting=csv.QUOTE_MINIMAL).writerow([text])
    return buf.getvalue().rstrip("\r\n")


def validate_and_save_image(file_storage, upload_dir, max_bytes=5 * 1024 * 1024):
    if not file_storage:
        raise ValueError("No image provided")
    head = file_storage.stream.read(max_bytes + 1)
    file_storage.stream.seek(0)
    if len(head) > max_bytes:
        raise ValueError("Image exceeds 5 MB")
    kind = None
    if head.startswith(b"\xff\xd8\xff"):
        kind = "jpg"
    elif head.startswith(b"\x89PNG\r\n\x1a\n"):
        kind = "png"
    elif head.startswith((b"GIF87a", b"GIF89a")):
        kind = "gif"
    elif len(head) >= 12 and head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        kind = "webp"
    if not kind:
        raise ValueError("Unsupported image type")
    os.makedirs(upload_dir, exist_ok=True)
    filename = f"{uuid.uuid4().hex}.{kind}"
    path = os.path.join(upload_dir, filename)
    with open(path, "wb") as out:
        remaining = file_storage.stream.read(max_bytes + 1)
        if len(remaining) > max_bytes:
            os.unlink(path)
            raise ValueError("Image exceeds 5 MB")
        out.write(remaining)
    return path


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            abort(401)
        return view(*args, **kwargs)
    return wrapped


def role_required(*roles):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("user_id"):
                abort(401)
            if session.get("role") not in roles:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


def validate_single_session(db_getter, user_id=None, token=None):
    from flask import current_app
    if user_id is None:
        user_id = session.get("user_id")
    if token is None:
        token = session.get("session_token")
    if not user_id or not token:
        return False
    db = db_getter() if callable(db_getter) else db_getter
    row = db.execute("SELECT active_session_token, is_active FROM users WHERE id=?", (user_id,)).fetchone()
    if not row or not row["is_active"]:
        return False
    return secrets.compare_digest(str(row["active_session_token"] or ""), str(token))
