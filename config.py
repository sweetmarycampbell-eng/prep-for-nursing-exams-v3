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

# Owner-editable labels and SEO copy for the free-practice front door.
HOME_FREE_PRACTICE_CTA_LABEL = "Try free practice"
FREE_PRACTICE_PAGE_TITLE = "Free TEAS 7 & HESI A2 Practice"
FREE_PRACTICE_PAGE_DESCRIPTION = (
    "Try published TEAS 7 or HESI A2 no-account practice, browse subject resources, "
    "or choose account-based free exams."
)
FREE_PRACTICE_HERO_COPY = {
    "available": (
        "Take published free practice for {tracks} without an account. Choose an "
        "available subject test, mixed test, or diagnostic, then review your results."
    ),
    "unavailable": (
        "Browse free subject pages and available flashcard previews. Published "
        "free exams that require an account are listed separately."
    ),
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

TEAS7_BLUEPRINT_UNSCORED_QUESTIONS = 20

# Owner-editable copy for the TEAS 7 landing page.
TEAS7_LANDING_COPY = {
    "page_title": "ATI TEAS 7 Practice Tests",
    "meta_description": (
        "Practice TEAS 7 with free questions, subject practice, clear explanations, "
        "and a four-section simulator. Review one-time access plans."
    ),
    "hero_eyebrow": "Make every practice session count",
    "hero_headline": "TEAS 7 practice tests with clear explanations for every answer.",
    "hero_lede": (
        "Practice tests and questions across {subjects}, with a full four-section "
        "simulator."
    ),
    "hero_primary_cta": "Try free TEAS 7 questions",
    "hero_secondary_cta": "See one-time plans",
    "blueprint_heading": "Four sections, one complete view.",
    "free_practice_heading": "Free TEAS 7 practice, by section.",
    "whats_inside_heading": "A clear view of what is inside.",
    "whats_inside_description": (
        "Build familiarity with each section, then use explanations and study tools "
        "to decide what to review next."
    ),
    "pricing_heading": "Plans start at ${price} for {track_label}.",
    "guides_heading": "TEAS 7 study guides.",
    "faq_heading": "Common questions about TEAS 7 practice.",
    "closing_heading": "Start with free TEAS 7 questions.",
    "closing_description": (
        "Explore free section questions and public practice before choosing a plan."
    ),
    "closing_cta": "Start free practice",
    "faqs": [
        (
            "How many questions and how much time are on the TEAS 7?",
            "The section blueprint shown here totals {question_total} questions and "
            "{minutes_total} minutes. Check ATI's current test-day guidance for "
            "official exam details.",
        ),
        (
            "What is a good TEAS 7 score?",
            "There is no single passing score. Each nursing program sets its own "
            "requirement, so ask your program which total and section scores it expects.",
        ),
        (
            "Can I use a calculator on the TEAS 7?",
            "Calculator availability and test-day rules can depend on the current exam "
            "interface and administration. Check ATI's current test-day guidance "
            "before your exam.",
        ),
        (
            "What question formats can I practice?",
            "Practice includes multiple choice, select all that apply, fill in the "
            "blank, ordered response, and hotspot questions.",
        ),
        (
            "What is included with a TEAS 7 plan?",
            "Plans cover one exam track, multiple practice tests per subject, unlimited "
            "retakes during active access, and study and performance tools.",
        ),
        (
            "Can I try TEAS 7 questions without an account?",
            "Yes. The free TEAS 7 section question pages can be read without an account. "
            "Public free tests and the short diagnostic are also available without "
            "an account when published questions are available.",
        ),
        (
            "How long does access last, and does it renew?",
            "Choose from the access periods shown on the plans below. Plans are "
            "one-time purchases and do not automatically renew.",
        ),
        (
            "What is the refund policy?",
            "Refund requests are reviewed individually under the published refund "
            "policy. Review that policy for details and how to contact support.",
        ),
        (
            "Is the TEAS 7 the same as the HESI A2?",
            "No. The TEAS 7 follows one fixed four-section blueprint, while schools "
            "choose which HESI A2 sections they require. Confirm your program's "
            "admission requirements before choosing an exam.",
        ),
    ],
}

# Owner-editable copy for the HESI A2 landing page. Verify the source against
# the planning figures and update both the citation and note before publishing.
HESI_A2_BLUEPRINT_SOURCE = (
    "Elsevier: Admission Assessment Exam Review, 6th edition",
    "https://shop.elsevier.com/books/admission-assessment-exam-review/hesi/978-0-443-11409-0",
)

HESI_A2_LANDING_COPY = {
    "page_title": "HESI A2 Practice Tests",
    "meta_description": (
        "Prepare for the HESI A2 subjects your program requires with free practice, "
        "clear rationales, and one-time access plans."
    ),
    "hero_eyebrow": "Build a plan around your requirements",
    "hero_headline": "HESI A2 practice tests for the subjects your program requires.",
    "hero_lede": (
        "Practice tests and questions across {subjects}, with clear rationales "
        "and flexible subject practice."
    ),
    "hero_primary_cta": "Try free HESI A2 questions",
    "hero_secondary_cta": "See one-time plans",
    "blueprint_heading": "Start with the subjects your program requires.",
    "blueprint_note": (
        "Programs select which HESI A2 subjects applicants take. Question counts "
        "and times below are planning references; confirm your program's specific "
        "requirements."
    ),
    "free_practice_heading": "Free HESI A2 questions by subject.",
    "whats_inside_heading": "Practice by subject, then review what you missed.",
    "whats_inside_description": (
        "Choose the subjects your program requires, work through practice, and use "
        "clear explanations and study tools to guide your next session."
    ),
    "pricing_heading": "Plans start at ${price} for {track_label}.",
    "guides_heading": "HESI A2 guides and exam comparisons.",
    "faq_heading": "Common questions about HESI A2 practice.",
    "closing_heading": "Start with free HESI A2 questions.",
    "closing_description": (
        "Explore free subject practice before choosing a one-time access plan."
    ),
    "closing_cta": "Start free HESI A2 practice",
    "faqs": [
        (
            "Which HESI A2 subjects will I need to take?",
            "Your school or program decides which HESI A2 subjects you need. Confirm "
            "your required sections and any test-day instructions with its admissions "
            "or nursing program.",
        ),
        (
            "How many questions and how much time are on the HESI A2?",
            "Question counts and timing can vary by subject and program. The table "
            "above is a planning reference, not a universal exam total; ask your "
            "program for the requirements that apply to you.",
        ),
        (
            "What score do I need to pass the HESI A2?",
            "There is no single passing score for every program. Ask the school you "
            "are applying to which score or subject thresholds it requires.",
        ),
        (
            "Can I use a calculator on the HESI A2?",
            "Calculator availability and permitted tools depend on your exam "
            "administration. Confirm the current instructions with your school or "
            "testing provider.",
        ),
        (
            "Can I retake a practice test?",
            "Paid access includes unlimited retakes during the active access period.",
        ),
        (
            "What is included in a HESI A2 plan?",
            "Plans include one exam track, multiple practice tests per subject, "
            "unlimited retakes during active access, and study and performance tools.",
        ),
        (
            "How long does access last, and does it renew?",
            "Choose from the access periods shown on the plans below. Plans are "
            "one-time purchases and do not automatically renew.",
        ),
        (
            "What is the refund policy?",
            "Refund requests are reviewed individually under the published refund "
            "policy. Review that policy for details and how to contact support.",
        ),
    ],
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
