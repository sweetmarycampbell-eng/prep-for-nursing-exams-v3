import os
from datetime import datetime, timezone

from flask import Flask, jsonify, redirect, render_template_string, request, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix

import config
from db import close_db, get_db, init_db
from exam_display import register_filters
from extensions import csrf, limiter
from security import render_text, validate_single_session
from subject_pages import SUBJECT_PAGE_REGISTRY


def create_app(test_config=None):
    app = Flask(__name__)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    app.config.from_object(config)
    app.config.update(
        TESTING=False,
        DATABASE=os.environ.get("DATABASE_PATH", config.DATABASE_PATH),
        WTF_CSRF_ENABLED=True,
        RATELIMIT_ENABLED=True,
    )
    app.config["FLASK_ENV"] = config.FLASK_ENV
    if test_config:
        app.config.update(test_config)
    configured_secret = (test_config or {}).get("SECRET_KEY") or os.environ.get("SECRET_KEY")
    if app.config["FLASK_ENV"] == "production":
        if not configured_secret or len(configured_secret) < 32:
            raise RuntimeError("SECRET_KEY is required and must contain at least 32 characters in production")
        app.config["SECRET_KEY"] = configured_secret
    app.config["SECRET_KEY"] = app.config.get("SECRET_KEY") or os.environ.get("SECRET_KEY") or config.SECRET_KEY
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = app.config["FLASK_ENV"] == "production"

    if app.config["TESTING"]:
        app.config["RATELIMIT_ENABLED"] = False

    csrf.init_app(app)
    limiter.storage_uri = os.environ.get("RATELIMIT_STORAGE_URI", "memory://")
    limiter.init_app(app)

    app.jinja_env.filters["render_text"] = render_text
    register_filters(app)
    app.teardown_appcontext(close_db)
    from routes.public import public
    from routes.auth import auth
    from routes.admin import admin
    from routes.student import student
    from routes.payments import payments
    app.register_blueprint(public)
    app.register_blueprint(auth)
    app.register_blueprint(admin)
    app.register_blueprint(student)
    app.register_blueprint(payments)

    @app.context_processor
    def shared_template_context():
        approved_reviews = get_db().execute(
            "SELECT COUNT(*) AS count FROM student_reviews WHERE status='approved'"
        ).fetchone()["count"]
        return {
            "site": config.SITE_CONFIG,
            "approved_review_count": approved_reviews,
            "last_updated": config.SITE_CONFIG["last_updated"],
            "subject_page_registry": SUBJECT_PAGE_REGISTRY,
        }

    @app.after_request
    def security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; "
            "script-src 'self' https://cdn.jsdelivr.net; frame-ancestors 'none'"
        )
        return response

    os.makedirs(os.path.dirname(app.config["DATABASE"]), exist_ok=True)
    init_db(app)
    from public_free_practice import run_free_practice_cleanup
    with app.app_context():
        run_free_practice_cleanup(get_db())

    @app.before_request
    def enforce_single_session():
        if request.endpoint == "healthz" or not session.get("user_id"):
            return None
        if not validate_single_session(get_db, session["user_id"], session.get("session_token")):
            session.clear()
            return None
        user = get_db().execute(
            "SELECT role,last_active_at FROM users WHERE id=?",
            (session["user_id"],),
        ).fetchone()
        if user and user["role"] == "student":
            now = datetime.now(timezone.utc)
            previous = None
            try:
                previous = datetime.fromisoformat(user["last_active_at"]) if user["last_active_at"] else None
            except (TypeError, ValueError):
                previous = None
            if previous and previous.tzinfo is None:
                previous = previous.replace(tzinfo=timezone.utc)
            if not previous or (now - previous).total_seconds() >= 300:
                get_db().execute(
                    "UPDATE users SET last_active_at=? WHERE id=?",
                    (now.isoformat(), session["user_id"]),
                )
                get_db().commit()
        return None

    @app.get("/healthz")
    def healthz():
        return jsonify({"status": "ok"}), 200

    @app.get("/favicon.ico")
    def favicon():
        return redirect(url_for("static", filename="img/favicon-32x32.png"), code=302)

    @app.errorhandler(400)
    def bad_request(error):
        return render_template_string(
            "<main><h1>Bad request</h1><p>The request could not be processed.</p></main>"
        ), 400

    @app.errorhandler(401)
    def unauthorized(error):
        return render_template_string(
            "<main><h1>Sign in required</h1><p>Please sign in to continue.</p></main>"
        ), 401

    @app.errorhandler(403)
    def forbidden(error):
        from flask import render_template
        return render_template("errors/403.html", page_title="Access unavailable | PrepForNursingExams",
                               meta_description="This page is unavailable.", canonical_url=config.SITE_CONFIG["canonical_base_url"],
                               og_image_url=config.SITE_CONFIG["canonical_base_url"].rstrip("/") + "/static/img/og-share.png"), 403

    @app.errorhandler(404)
    def not_found(error):
        from flask import render_template
        return render_template("errors/404.html", page_title="Page not found | PrepForNursingExams",
                               meta_description="This page does not exist or is no longer available.",
                               canonical_url=config.SITE_CONFIG["canonical_base_url"],
                               og_image_url=config.SITE_CONFIG["canonical_base_url"].rstrip("/") + "/static/img/og-share.png"), 404

    @app.errorhandler(413)
    def too_large(error):
        return render_template_string(
            "<main><h1>Upload too large</h1><p>Each upload is limited to 50 MB in total. "
            "Go back and send fewer files at a time.</p></main>"
        ), 413

    @app.errorhandler(500)
    def server_error(error):
        from flask import render_template
        return render_template("errors/500.html", page_title="Request unavailable | PrepForNursingExams",
                               meta_description="We could not complete that request.",
                               canonical_url=config.SITE_CONFIG["canonical_base_url"],
                               og_image_url=config.SITE_CONFIG["canonical_base_url"].rstrip("/") + "/static/img/og-share.png"), 500

    return app
