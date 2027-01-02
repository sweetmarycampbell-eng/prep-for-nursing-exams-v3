import os
import secrets
import sys

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
FLASK_ENV = os.environ.get("FLASK_ENV", os.environ.get("APP_ENV", "development")).lower()

DATA_DIR = os.environ.get("DATA_DIR", os.path.join(BASE_DIR, "data"))
os.makedirs(DATA_DIR, exist_ok=True)
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)
# Largest request body accepted (bulk image uploads). Each image is still capped at 5 MB.
MAX_CONTENT_LENGTH = 50 * 1024 * 1024
DATABASE_PATH = os.path.join(DATA_DIR, "prep_nursing.db")

SECRET_KEY = os.environ.get("SECRET_KEY")
if FLASK_ENV == "production":
    if not SECRET_KEY or len(SECRET_KEY) < 32:
        raise RuntimeError("SECRET_KEY is required and must contain at least 32 characters in production")
else:
    if not SECRET_KEY:
        SECRET_KEY = secrets.token_urlsafe(48)
        print("WARNING: Using an ephemeral SECRET_KEY in development.", file=sys.stderr)

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SECURE = FLASK_ENV == "production"

SITE_CONFIG = {
    "brand_name": "PrepForNursingExams",
    "support_email": "support@prepfornursingexams.com",
    "canonical_base_url": os.environ.get("PUBLIC_BASE_URL", "https://www.prepfornursingexams.com"),
    "legal_entity": "PrepForNursingExams",
    "last_updated": "December 28, 2026",
    "support_response_time": "We typically respond within 1–2 business days.",
    "office_address": "",
    "phone": "",
    "testimonials": [],
}

TRACK_SUBJECT_PRESETS = {
    "teas7": {
        "Reading": (45, 55),
        "Mathematics": (38, 57),
        "Science": (50, 60),
        "English & Language Usage": (37, 37),
    },
    "hesi_a2": {
        "Math": (50, 50),
        "Reading": (47, 60),
        "Vocabulary": (50, 50),
        "Grammar": (50, 50),
        "Biology": (25, 25),
        "Chemistry": (25, 25),
        "Anatomy & Physiology": (25, 25),
        "Physics": (25, 25),
    },
}

try:
    PUBLIC_SUBJECT_PAGE_QUESTION_LIMIT = int(
        os.environ.get("PUBLIC_SUBJECT_PAGE_QUESTION_LIMIT", "10")
    )
except ValueError as exc:
    raise RuntimeError("PUBLIC_SUBJECT_PAGE_QUESTION_LIMIT must be a whole number") from exc
if PUBLIC_SUBJECT_PAGE_QUESTION_LIMIT < 0:
    raise RuntimeError("PUBLIC_SUBJECT_PAGE_QUESTION_LIMIT cannot be negative")

try:
    PUBLIC_FLASHCARD_PREVIEW_COUNT = int(
        os.environ.get("PUBLIC_FLASHCARD_PREVIEW_COUNT", "5")
    )
except ValueError as exc:
    raise RuntimeError("PUBLIC_FLASHCARD_PREVIEW_COUNT must be a whole number") from exc
if not 1 <= PUBLIC_FLASHCARD_PREVIEW_COUNT <= 30:
    raise RuntimeError("PUBLIC_FLASHCARD_PREVIEW_COUNT must be between 1 and 30")

# Capture real product screenshots and set an accurate alt description to show an image.
# Paths are relative to static/; empty paths keep the text-only feature card.
FEATURE_SHOWCASE_SCREENSHOTS = {
    "teas7": {
        "question_formats": {"path": "", "alt": ""},
        "rationales": {"path": "", "alt": ""},
        "analytics": {"path": "", "alt": ""},
        "missed_review": {"path": "", "alt": ""},
    },
    "hesi_a2": {
        "question_formats": {"path": "", "alt": ""},
        "rationales": {"path": "", "alt": ""},
        "analytics": {"path": "", "alt": ""},
        "missed_review": {"path": "", "alt": ""},
    },
}

PLAN_CATALOG = {
    "days_30": {"name": "30 Days Access", "amount_minor": 5900, "access_days": 30},
    "days_60": {"name": "60 Days Access", "amount_minor": 8900, "access_days": 60, "badge": "Most Popular"},
    "days_90": {"name": "90 Days Access", "amount_minor": 13900, "access_days": 90, "badge": "Best Value"},
}

# Owner-provided draft copy; set to an empty string to hide the message.
PRICING_MESSAGE = os.environ.get(
    "PRICING_MESSAGE",
    "One-time payment. No subscription and no auto-renewal.",
).strip()

# Owner-provided trust copy. Leave empty until the wording is approved.
QUESTION_REVIEW_TEXT = os.environ.get("QUESTION_REVIEW_TEXT", "").strip()
GUARANTEE_TEXT = os.environ.get("GUARANTEE_TEXT", "").strip()
REFUND_SUMMARY = os.environ.get("REFUND_SUMMARY", "").strip()

try:
    PUBLIC_REVIEW_PREVIEW_COUNT = int(
        os.environ.get("PUBLIC_REVIEW_PREVIEW_COUNT", "3")
    )
except ValueError as exc:
    raise RuntimeError("PUBLIC_REVIEW_PREVIEW_COUNT must be a whole number") from exc
if not 1 <= PUBLIC_REVIEW_PREVIEW_COUNT <= 30:
    raise RuntimeError("PUBLIC_REVIEW_PREVIEW_COUNT must be between 1 and 30")

PAYSTACK_SECRET_KEY = os.environ.get("PAYSTACK_SECRET_KEY", "")
PAYSTACK_PUBLIC_KEY = os.environ.get("PAYSTACK_PUBLIC_KEY", "")
PAYSTACK_BASE_URL = os.environ.get("PAYSTACK_BASE_URL", "https://api.paystack.co").rstrip("/")
DISPLAY_TIME_ZONE = os.environ.get("DISPLAY_TIME_ZONE", "Africa/Nairobi")
try:
    PUBLIC_DIAGNOSTIC_QUESTION_COUNT = int(os.environ.get("PUBLIC_DIAGNOSTIC_QUESTION_COUNT", "20"))
    PUBLIC_DIAGNOSTIC_DURATION_MINUTES = int(os.environ.get("PUBLIC_DIAGNOSTIC_DURATION_MINUTES", "25"))
except ValueError as exc:
    raise RuntimeError("Public diagnostic settings must be whole numbers") from exc
if PUBLIC_DIAGNOSTIC_QUESTION_COUNT < 1:
    raise RuntimeError("PUBLIC_DIAGNOSTIC_QUESTION_COUNT must be at least 1")
if PUBLIC_DIAGNOSTIC_DURATION_MINUTES < 0:
    raise RuntimeError("PUBLIC_DIAGNOSTIC_DURATION_MINUTES cannot be negative")
PUBLIC_DIAGNOSTIC_EMAIL_CAPTURE_ENABLED = os.environ.get(
    "PUBLIC_DIAGNOSTIC_EMAIL_CAPTURE_ENABLED", "false"
).strip().lower() in {"1", "true", "yes", "on"}
PUBLIC_FREE_TEST_TIMED_BY_DEFAULT = os.environ.get(
    "PUBLIC_FREE_TEST_TIMED_BY_DEFAULT", "true"
).strip().lower() in {"1", "true", "yes", "on"}
PUBLIC_FREE_TEST_ATTEMPT_TTL_HOURS = 48
PUBLIC_FREE_TEST_ATTEMPT_RETENTION_DAYS = max(
    1, (PUBLIC_FREE_TEST_ATTEMPT_TTL_HOURS + 23) // 24
)
PUBLIC_DIAGNOSTIC_LEAD_RETENTION_DAYS = 90
PUBLIC_FREE_TEST_STATS_RETENTION_DAYS = 365
PUBLIC_MIN_QUESTIONS_PER_SUBJECT = 5
PUBLIC_DIAGNOSTIC_CONSENT_TEXT = os.environ.get(
    "PUBLIC_DIAGNOSTIC_CONSENT_TEXT",
    "I consent to my email being stored for optional follow-up.",
)
PUBLIC_DIAGNOSTIC_CONSENT_TEXT_MAX_LENGTH = 500
PUBLIC_FREE_PRACTICE_SETTING_RANGES = {
    "diagnostic_questions_teas7": (1, 100),
    "diagnostic_questions_hesi_a2": (1, 100),
    "diagnostic_duration_minutes": (0, 180),
    "subject_page_sample_limit": (0, 30),
    "min_questions_per_subject": (1, 100),
    "attempt_retention_days": (1, 30),
    "lead_retention_days": (1, 365),
    "stats_retention_days": (1, 730),
}
try:
    REFERRAL_BONUS_DAYS = int(os.environ.get("REFERRAL_BONUS_DAYS", "7"))
except ValueError as exc:
    raise RuntimeError("REFERRAL_BONUS_DAYS must be a whole number") from exc
if REFERRAL_BONUS_DAYS < 0:
    raise RuntimeError("REFERRAL_BONUS_DAYS cannot be negative")
