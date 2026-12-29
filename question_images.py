"""Shared helpers for question and passage images."""
import io
import os
import re
import shutil
import stat
import zipfile
import zlib

from flask import abort, current_app, send_from_directory
from werkzeug.datastructures import FileStorage

from db import get_db, utcnow
from security import validate_and_save_image

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_BULK_FILES = 200
MAX_BULK_BYTES = 100 * 1024 * 1024  # uncompressed total for one bulk upload
MAX_ZIP_ENTRIES = 1000
MIN_FREE_BYTES = 100 * 1024 * 1024  # keep room for the database on the same disk
MAX_ALT_LENGTH = 500
MAX_CAPTION_LENGTH = 300

ALLOWED_EXTENSIONS = {"jpg", "jpeg", "png", "gif", "webp"}
MIMETYPES = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif", "webp": "image/webp"}
IGNORED_ZIP_FILES = {".DS_Store", "Thumbs.db", "desktop.ini"}


def upload_root():
    return os.path.abspath(current_app.config["UPLOAD_DIR"])


def extension(name):
    return name.rsplit(".", 1)[-1].lower() if name and "." in name else ""


def clean_text(value, label, limit):
    text = " ".join(str(value or "").split())
    if len(text) > limit:
        raise ValueError("{} must be {} characters or fewer.".format(label, limit))
    return text


def clean_image_text(alt, caption, require_alt=True, alt_label="Alt text", caption_label="Caption"):
    alt = clean_text(alt, alt_label, MAX_ALT_LENGTH)
    caption = clean_text(caption, caption_label, MAX_CAPTION_LENGTH)
    if require_alt and not alt:
        raise ValueError("{} is required when an image is attached. Describe the image for screen readers.".format(alt_label))
    return alt or None, caption or None


def ensure_free_space(needed=MAX_IMAGE_BYTES):
    root = upload_root()
    os.makedirs(root, exist_ok=True)
    if shutil.disk_usage(root).free - needed < MIN_FREE_BYTES:
        raise ValueError("Not enough storage space is left for more images.")


def save_image(file_storage):
    """Stricter wrapper for new uploads: allowed extension plus the content check."""
    name = (getattr(file_storage, "filename", "") or "")
    if extension(name) not in ALLOWED_EXTENSIONS:
        raise ValueError("Unsupported image type. Use a JPG, PNG, GIF, or WebP file.")
    ensure_free_space()
    return os.path.abspath(validate_and_save_image(file_storage, upload_root(), MAX_IMAGE_BYTES))


def stored_file(name):
    """Return the path of a plain file directly inside the uploads folder, or None."""
    if not name or name != os.path.basename(name) or name.startswith(".") or "\\" in name or "\x00" in name:
        return None
    path = os.path.join(upload_root(), name)
    if os.path.islink(path) or not os.path.isfile(path):
        return None
    return path


def serve_image(name):
    path = stored_file(name)
    if not path:
        abort(404)
    kind = extension(name)
    if kind not in MIMETYPES:
        with open(path, "rb") as handle:
            head = handle.read(16)
        if head.startswith(b"\xff\xd8\xff"):
            kind = "jpg"
        elif head.startswith(b"\x89PNG\r\n\x1a\n"):
            kind = "png"
        elif head.startswith((b"GIF87a", b"GIF89a")):
            kind = "gif"
        elif head.startswith(b"RIFF") and head[8:12] == b"WEBP":
            kind = "webp"
        else:
            abort(404)
    response = send_from_directory(upload_root(), name, mimetype=MIMETYPES[kind], max_age=3600)
    response.cache_control.public = False
    response.cache_control.private = True
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def question_image_visible(question):
    """Hotspots always show their image. Other types show it only with alt text,
    so images left over from before this feature stay hidden."""
    if not question["image_path"]:
        return False
    return question["question_type"] == "hotspot" or bool(question["image_alt"])


def is_library_image(name):
    return get_db().execute("SELECT 1 FROM image_library WHERE stored_name=?", (name,)).fetchone() is not None


def image_usage(db=None):
    db = db or get_db()
    usage = {}
    for table in ("questions", "passages"):
        for row in db.execute("SELECT image_path FROM {} WHERE image_path IS NOT NULL".format(table)).fetchall():
            name = os.path.basename(row[0])
            usage[name] = usage.get(name, 0) + 1
    return usage


def resolve_image_reference(reference):
    """Map a CSV reference (stored filename or library name) to a stored filename."""
    reference = (reference or "").strip()
    if not reference or "/" in reference or "\\" in reference or reference.startswith("."):
        return None
    if stored_file(reference):
        return reference
    row = get_db().execute("SELECT stored_name FROM image_library WHERE original_name=?", (reference,)).fetchone()
    return row["stored_name"] if row and stored_file(row["stored_name"]) else None


# Bulk upload

def _zip_member_is_unsafe(info):
    name = info.filename
    if not name or "\x00" in name or "\\" in name or name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        return True
    if ".." in name.split("/"):
        return True
    return stat.S_ISLNK(info.external_attr >> 16)


def _library_name(name):
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    base = "".join(ch for ch in base if ch.isprintable()).strip()
    return base


class BulkUpload:
    def __init__(self, user_id):
        self.db = get_db()
        self.user_id = user_id
        self.saved = []
        self.rejected = []
        self.ignored = 0
        self.count = 0
        self.total = 0

    def reject(self, name, reason):
        self.rejected.append({"name": (name or "(unnamed)")[:200], "reason": reason})

    def _take(self, name, size):
        if self.count >= MAX_BULK_FILES:
            self.reject(name, "Too many images in one upload (limit {}).".format(MAX_BULK_FILES))
            return False
        self.count += 1
        if size > MAX_IMAGE_BYTES:
            self.reject(name, "Image exceeds 5 MB.")
            return False
        if self.total + size > MAX_BULK_BYTES:
            self.reject(name, "This upload is over the {} MB total limit.".format(MAX_BULK_BYTES // (1024 * 1024)))
            return False
        self.total += size
        return True

    def _check_name(self, name):
        if extension(name) not in ALLOWED_EXTENSIONS:
            self.reject(name, "Only JPG, PNG, GIF, and WebP images are accepted.")
            return False
        base = _library_name(name)
        if base.startswith(".") or len(base) > 150:
            self.reject(name, "Use a filename under 150 characters that does not start with a dot.")
            return False
        return True

    def _store(self, name, data):
        base = _library_name(name)
        existing = self.db.execute("SELECT * FROM image_library WHERE original_name=?", (base,)).fetchone()
        if existing:
            path = stored_file(existing["stored_name"])
            if path:
                with open(path, "rb") as handle:
                    same = handle.read(MAX_IMAGE_BYTES + 1) == data
                if same:
                    self.saved.append({"original_name": existing["original_name"],
                                       "stored_name": existing["stored_name"], "reused": True})
                else:
                    self.reject(name, "A different image with this name is already in the library. Rename the file or delete the old one.")
                return
            self.db.execute("DELETE FROM image_library WHERE id=?", (existing["id"],))
        try:
            path = save_image(FileStorage(stream=io.BytesIO(data), filename=base))
        except ValueError as exc:
            self.reject(name, str(exc))
            return
        stored = os.path.basename(path)
        try:
            self.db.execute(
                "INSERT INTO image_library(original_name,stored_name,size_bytes,created_by,created_at) VALUES (?,?,?,?,?)",
                (base, stored, len(data), self.user_id, utcnow()),
            )
            self.db.commit()
        except Exception:
            self.db.rollback()
            os.remove(path)
            raise
        self.saved.append({"original_name": base, "stored_name": stored, "reused": False})

    def add(self, file_storage):
        name = file_storage.filename or ""
        if extension(name) == "zip":
            self._add_zip(name, file_storage.stream)
            return
        if not self._check_name(name):
            return
        data = file_storage.stream.read(MAX_IMAGE_BYTES + 1)
        if self._take(name, len(data)):
            self._store(name, data)

    def _add_zip(self, zip_name, stream):
        limit = current_app.config.get("MAX_CONTENT_LENGTH") or 50 * 1024 * 1024
        # Copy into memory: older upload streams lack methods zipfile needs.
        buffer = io.BytesIO(stream.read(limit + 1))
        try:
            archive = zipfile.ZipFile(buffer)
        except (zipfile.BadZipFile, OSError, ValueError):
            self.reject(zip_name, "This is not a valid zip file.")
            return
        with archive:
            infos = archive.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                self.reject(zip_name, "The zip file has too many entries.")
                return
            if any(_zip_member_is_unsafe(info) for info in infos):
                self.reject(zip_name, "The zip file contains an unsafe path or link, so none of it was imported.")
                return
            for info in infos:
                if info.is_dir():
                    continue
                parts = info.filename.split("/")
                if parts[0] == "__MACOSX" or parts[-1] in IGNORED_ZIP_FILES:
                    self.ignored += 1
                    continue
                if info.flag_bits & 0x1:
                    self.reject(info.filename, "Encrypted zip entries are not supported.")
                    continue
                if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    self.reject(info.filename, "This zip compression method is not supported.")
                    continue
                if not self._check_name(info.filename) or not self._take(info.filename, info.file_size):
                    continue
                try:
                    with archive.open(info) as member:
                        data = member.read(MAX_IMAGE_BYTES + 1)
                except (zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError, EOFError, zlib.error, ValueError):
                    self.reject(info.filename, "This zip entry could not be read.")
                    continue
                if len(data) > MAX_IMAGE_BYTES:
                    self.reject(info.filename, "Image exceeds 5 MB.")
                    continue
                self._store(info.filename, data)
