import hashlib
import json
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin

from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import config
import question_images
from config import PLAN_CATALOG, SITE_CONFIG
from db import get_db, utcnow
from exam_redirects import exam_entry_links, signed_in_track
from public_free_practice import (
    get_public_setting,
    record_started_stat,
    record_submitted_stat,
    run_free_practice_cleanup,
)
from exam_display import (
    TRACK_LABELS,
    format_answer,
    group_questions_by_passage,
    plain_text,
    render_distractor_notes,
)
from extensions import limiter
from grading import grade_question
from guides import (
    GUIDE_TRACKS,
    GUIDES,
    GUIDES_PATH,
    guides_for_track,
    is_published_guide,
    published_guides,
)
from public_free_tests import (
    PUBLIC_TRACKS,
    diagnostic_question_set,
    load_public_questions,
    public_subject_catalog,
    subject_slug,
)
from sample_questions import SAMPLE_PAGES, SAMPLE_PATH_PREFIX, sample_slug_for_subject
from subject_pages import (
    HESI_SUBJECT_PATH_PREFIX,
    SUBJECT_PAGE_REGISTRY,
    SUBJECT_PAGES_BY_TRACK_AND_SLUG,
    subject_page_faqs,
)

public = Blueprint("public", __name__)


def _format_price_minor(amount_minor):
    dollars, cents = divmod(int(amount_minor), 100)
    return "{}.{:02d}".format(dollars, cents) if cents else str(dollars)


def _lowest_plan_amount_minor():
    return min(plan["amount_minor"] for plan in PLAN_CATALOG.values())


def _plan_price_summary():
    return ", ".join(
        "${} for {} days".format(
            _format_price_minor(plan["amount_minor"]), plan["access_days"]
        )
        for plan in PLAN_CATALOG.values()
    )


def _plan_display_prices():
    return {
        key: _format_price_minor(plan["amount_minor"])
        for key, plan in PLAN_CATALOG.items()
    }


def _approved_reviews(track, limit=None):
    query = """SELECT display_name, track, rating, score_achieved, quote, approved_at
               FROM student_reviews
               WHERE status='approved' AND track=?
               ORDER BY approved_at DESC, id DESC"""
    params = [track]
    if limit is not None:
        query += " LIMIT ?"
        params.append(limit)
    return get_db().execute(query, params).fetchall()


def _feature_depth_counts(track):
    db = get_db()
    return {
        "tests": db.execute(
            "SELECT COUNT(*) FROM exams WHERE track=? AND is_published=1",
            (track,),
        ).fetchone()[0],
        "questions": db.execute(
            "SELECT COUNT(*) FROM questions WHERE track=? AND qa_status='published'",
            (track,),
        ).fetchone()[0],
        "flashcards": db.execute(
            "SELECT COUNT(*) FROM flashcards WHERE track=? AND is_published=1",
            (track,),
        ).fetchone()[0],
    }


def _published_test_counts_by_subject(track):
    rows = get_db().execute(
        """SELECT subject, COUNT(*) AS test_count
           FROM exams
           WHERE track=? AND is_published=1
           GROUP BY subject""",
        (track,),
    ).fetchall()
    return {row["subject"]: row["test_count"] for row in rows}


def _public_flashcard_track_summaries(track=None):
    decks = _public_flashcard_decks(get_db(), track)
    summaries = []
    for track_slug, track_key in PUBLIC_TRACKS.items():
        track_decks = [deck for deck in decks if deck["track"] == track_key]
        if track_decks:
            summaries.append({
                "track": track_key,
                "track_slug": track_slug,
                "track_label": TRACK_LABELS[track_key],
                "path": url_for("public.flashcards_track", track_slug=track_slug),
                "deck_count": len(track_decks),
                "card_count": sum(deck["card_count"] for deck in track_decks),
            })
    return summaries


def _feature_screenshot(track, key):
    screenshot = config.FEATURE_SHOWCASE_SCREENSHOTS[track][key]
    path = (screenshot.get("path") or "").strip()
    alt = (screenshot.get("alt") or "").strip()
    if not path:
        return None
    if not alt:
        raise RuntimeError(
            "FEATURE_SHOWCASE_SCREENSHOTS[{}][{}] requires alt text".format(
                track, key
            )
        )
    static_root = os.path.realpath(current_app.static_folder)
    image_path = os.path.realpath(os.path.join(static_root, path))
    if os.path.commonpath((static_root, image_path)) != static_root:
        raise RuntimeError(
            "Feature showcase image paths must stay inside the static folder"
        )
    if not os.path.isfile(image_path):
        raise RuntimeError(
            "Configured feature screenshot does not exist: {}".format(path)
        )
    return {"path": path, "alt": alt}


def _feature_showcase_items(track):
    items = [
        {
            "key": "question_formats",
            "eyebrow": "Question formats",
            "title": "Five question formats",
            "description": "Question formats help you practice the variety you may encounter.",
            "points": [
                ("Multiple choice", "Evaluate one best answer."),
                ("Select all that apply", "Choose every correct response."),
                ("Fill in the blank", "Recall a term, value, or formula."),
                ("Ordered response", "Place items in the correct sequence."),
                ("Hotspot", "Identify a location on a visual."),
            ],
        },
        {
            "key": "rationales",
            "eyebrow": "Answer review",
            "title": "Five-part rationale review",
            "description": "Review the answer and its supporting explanations after a practice attempt.",
            "points": [
                ("Correct answer", "See the keyed answer."),
                ("Concept", "Review the core concept."),
                ("Reasoning steps", "Follow the explanation."),
                ("Distractor notes", "Review why other choices miss."),
                ("Memory cue", "Use the cue during review."),
            ],
        },
        {
            "key": "analytics",
            "eyebrow": "Study analytics",
            "title": "Read patterns in your practice",
            "description": "Analytics are based on your submitted practice attempts.",
            "points": [
                ("Readiness Predictor", "Review a score and subject-coverage signal."),
                ("Subtopic Heatmap", "Compare accuracy, time, and mastery by subtopic."),
                ("Time-Sink Quadrant", "See where responses are fast or slow, right or wrong."),
                ("Answer-Change Forensics", "Compare first and final answers."),
            ],
        },
        {
            "key": "missed_review",
            "eyebrow": "Spaced repetition",
            "title": "Return to missed questions",
            "description": "Practice missed scored questions again as they become due.",
            "points": [
                ("Leitner boxes", "Correct review answers move forward through the boxes."),
                ("Retry", "A missed answer returns to Box 1."),
            ],
        },
    ]
    return [
        {
            **item,
            "screenshot": _feature_screenshot(track, item["key"]),
        }
        for item in items
    ]


FAQS = [
    ("Getting Started", "What is PrepForNursingExams?", "PrepForNursingExams is an independent study platform for ATI TEAS 7 and HESI A2 preparation, with structured practice, explanations, and study tools."),
    ("Getting Started", "Can I try questions before choosing a plan?", "Yes. Visit Free Practice to see published free sample exams. A free account is required to save scores and track weak subtopics."),
    ("Getting Started", "Do I need to choose one exam track?", "Choose ATI TEAS 7 or HESI A2 based on your program’s requirements. Access is organized by track."),
    ("TEAS 7 & HESI A2", "How is TEAS 7 practice organized?", "TEAS 7 preparation is organized into Reading, Mathematics, Science, and English & Language Usage, with multiple practice tests per subject and a locked four-section simulator."),
    ("TEAS 7 & HESI A2", "Can I choose HESI A2 subjects?", "Yes. HESI A2 preparation supports customizable required subjects so you can focus on the sections your program requires."),
    ("TEAS 7 & HESI A2", "What question formats are supported?", "Practice supports multiple choice, select-all-that-apply, fill-in-the-blank, ordered response, and hotspot questions."),
    ("Billing & Access", "Are plans subscriptions?", "No. Plans are one-time purchases with no auto-renewal."),
    ("Billing & Access", "Can I retake a practice test?", "Paid access includes unlimited retakes during the active access period and multiple practice tests per subject."),
    ("Billing & Access", "When does access expire?", "Access expires at the end of the selected 30-, 60-, or 90-day period."),
    ("Technical Support", "Does the site work on mobile devices?", "Both public pages and practice/exam screens are responsive on phones, tablets, and desktops."),
    ("Technical Support", "How do I contact support?", "Email support@prepfornursingexams.com or use the contact form. We typically respond within 1–2 business days."),
]

LEGAL_CONTENT = {
    "terms": {
        "title": "Terms of Service",
        "sections": [
            ("Using the service", "PrepForNursingExams provides independent educational practice and study tools. You are responsible for keeping your account credentials secure and for using the service lawfully."),
            ("Educational information", "Practice materials are intended for exam preparation and do not guarantee admission, a particular score, or exam outcomes. Verify current requirements with your school and the relevant exam provider."),
            ("Plans and access", "Plans are one-time purchases for the stated access period. They do not automatically renew. Access is personal to the purchasing account and may not be resold or shared."),
            ("Acceptable use", "Do not disrupt the service, attempt unauthorized access, copy or redistribute protected content, or use the service to infringe another person’s rights."),
            ("Availability and changes", "We may update content and features to maintain the service. We will make reasonable efforts to keep the service available and to protect account information."),
            ("Contact", "Questions about these terms can be sent to support@prepfornursingexams.com."),
        ],
    },
    "privacy": {
        "title": "Privacy Policy",
        "sections": [
            ("Information we use", "We use account details, study activity, support messages, and purchase records to provide and maintain the learning service."),
            ("How information is used", "Information is used to secure accounts, save progress, provide requested support, improve study tools, and administer purchased access. We do not publish student reviews unless they have been approved for publication."),
            ("Security and retention", "We use reasonable technical and organizational safeguards. Information is retained only as needed for service, security, legal, and recordkeeping purposes."),
            ("Your choices", "You can contact support to ask about your account information or request assistance. Email nudges can be disabled in account preferences."),
            ("Cookies and service providers", "Essential session cookies support login and security. Operational providers may process information only to provide services on our behalf."),
            ("Contact", "Privacy questions can be sent to support@prepfornursingexams.com."),
        ],
    },
    "refund-policy": {
        "title": "Refund Policy",
        "sections": [
            ("One-time access plans", "Plans are one-time purchases for 30, 60, or 90 days and do not auto-renew. The access period begins when access is activated for the selected track."),
            ("Requesting help", "If a purchase is duplicated, access was not provided, or a technical problem prevents use, contact support@prepfornursingexams.com with the account email and payment reference so we can investigate."),
            ("Review", "Refund requests are reviewed individually, including the purchase status, access activation, and applicable payment-provider rules. This policy does not limit rights that cannot be excluded under applicable law."),
            ("Contact", "Please contact support@prepfornursingexams.com for billing assistance."),
        ],
    },
    "copyright": {
        "title": "Copyright & DMCA",
        "sections": [
            ("Independent preparation resource", "PrepForNursingExams is an independent educational preparation resource and is not affiliated with, endorsed by, or sponsored by ATI, Assessment Technologies Institute, Elsevier, or HESI."),
            ("Trademarks", "ATI®, TEAS®, Elsevier®, and HESI® are trademarks of their respective owners. These names are used only to identify the examinations for which independent preparation is offered."),
            ("Copyright concerns", "If you believe content on this service infringes your copyright, send a notice to support@prepfornursingexams.com identifying the protected work, the material at issue, your contact information, and a good-faith statement that the use is unauthorized."),
            ("Response", "We review complete notices and may remove or restrict access to material while investigating. Knowingly material misrepresentations may have legal consequences."),
        ],
    },
}


def page_meta(title, description, path, jsonld=None):
    base = SITE_CONFIG["canonical_base_url"].rstrip("/") + "/"
    return {
        "page_title": title,
        "meta_description": description,
        "canonical_url": urljoin(base, path.lstrip("/")),
        "og_image_url": urljoin(base, "static/img/og-share.png"),
        "jsonld": jsonld or {
            "@context": "https://schema.org",
            "@type": "WebPage",
            "name": title,
            "url": urljoin(base, path.lstrip("/")),
            "description": description,
        },
    }


def public_test_catalog(track=None):
    grouped = public_subject_catalog(get_db(), track)
    catalogs = {}
    for track_key, subjects in grouped.items():
        track_slug = next(
            slug for slug, value in PUBLIC_TRACKS.items() if value == track_key
        )
        catalogs[track_key] = {
            "track_slug": track_slug,
            "track_label": TRACK_LABELS[track_key],
            "mixed_url": url_for("public.mixed_free_test", track_slug=track_slug),
            "diagnostic_url": url_for("public.free_diagnostic", track_slug=track_slug),
            "subjects": [
                {
                    **subject,
                    "url": url_for(
                        "public.free_subject_test",
                        track_slug=track_slug,
                        subject_slug=subject["slug"],
                    ),
                }
                for subject in subjects
            ],
        }
    return catalogs


@public.get("/")
def home():
    jsonld = [
        {
            "@context": "https://schema.org",
            "@type": "EducationalOrganization",
            "name": SITE_CONFIG["brand_name"],
            "url": SITE_CONFIG["canonical_base_url"],
            "email": SITE_CONFIG["support_email"],
            "description": "Independent ATI TEAS 7 and HESI A2 exam preparation with structured practice and study tools.",
        },
        {
            "@context": "https://schema.org",
            "@type": "WebSite",
            "name": SITE_CONFIG["brand_name"],
            "url": SITE_CONFIG["canonical_base_url"],
        },
    ]
    meta = page_meta(
        "TEAS 7 & HESI A2 Practice Tests | PrepForNursingExams",
        "Nursing entrance exam practice for the ATI TEAS 7 and HESI A2. Start with free practice questions, then study with clear rationales and analytics.",
        "/",
        jsonld,
    )
    catalogs = public_test_catalog()
    featured_catalog = catalogs.get("teas7") or catalogs.get("hesi_a2")
    if featured_catalog:
        free_practice_url = featured_catalog["diagnostic_url"]
    else:
        free_practice_url = url_for(
            "public.sample_questions", slug=next(iter(SAMPLE_PAGES))
        )
    return render_template(
        "public/home.html",
        sample_pages=SAMPLE_PAGES,
        lowest_plan_price=_format_price_minor(_lowest_plan_amount_minor()),
        home_free_practice_url=free_practice_url,
        home_free_practice_cta_label=config.HOME_FREE_PRACTICE_CTA_LABEL,
        flashcard_preview_tracks=_public_flashcard_track_summaries(),
        **meta,
    )


@public.get("/teas-7")
def teas7():
    blueprint = [
        (subject, question_count, minutes)
        for subject, (question_count, minutes) in config.TRACK_SUBJECT_PRESETS[
            "teas7"
        ].items()
    ]
    blueprint_totals = {
        "questions": sum(question_count for _, question_count, _ in blueprint),
        "minutes": sum(minutes for _, _, minutes in blueprint),
    }
    blueprint_totals["unscored"] = config.TEAS7_BLUEPRINT_UNSCORED_QUESTIONS
    blueprint_totals["scored"] = (
        blueprint_totals["questions"] - blueprint_totals["unscored"]
    )
    subject_names = [subject for subject, _, _ in blueprint]
    if len(subject_names) > 1:
        subject_list = "{}, and {}".format(
            ", ".join(subject_names[:-1]), subject_names[-1]
        )
    else:
        subject_list = ", ".join(subject_names)
    landing_copy = config.TEAS7_LANDING_COPY
    faq_items = [
        {
            "question": question.strip(),
            "answer": answer.format(
                question_total=blueprint_totals["questions"],
                minutes_total=blueprint_totals["minutes"],
            ).strip(),
        }
        for question, answer in landing_copy["faqs"]
        if question.strip() and answer.strip()
    ]
    course_schema = {
        "@context": "https://schema.org",
        "@type": "Course",
        "name": "ATI TEAS 7 Exam Preparation",
        "provider": {"@type": "Organization", "name": SITE_CONFIG["brand_name"]},
    }
    meta = page_meta(
        landing_copy["page_title"],
        landing_copy["meta_description"],
        "/teas-7",
        course_schema,
    )
    additional_jsonld = [
        breadcrumb_schema([("Home", "/"), ("TEAS 7", "/teas-7")])
    ]
    if faq_items:
        additional_jsonld.insert(
            0,
            {
                "@context": "https://schema.org",
                "@type": "FAQPage",
                "mainEntity": [
                    {
                        "@type": "Question",
                        "name": item["question"],
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": item["answer"],
                        },
                    }
                    for item in faq_items
                ],
            },
        )
    meta["additional_jsonld"] = additional_jsonld
    return render_template(
        "public/teas7.html", blueprint=blueprint, sample_pages=SAMPLE_PAGES,
        blueprint_totals=blueprint_totals,
        landing_copy=landing_copy,
        hero_lede=landing_copy["hero_lede"].format(subjects=subject_list),
        faq_items=faq_items,
        free_practice_url=url_for("public.free_practice", track="teas7"),
        pricing_url=url_for("public.pricing", track="teas7"),
        guides=guides_for_track("teas7"),
        public_test_catalog=public_test_catalog("teas7"),
        plans=PLAN_CATALOG,
        plan_prices=_plan_display_prices(),
        plan_track="teas7",
        track_label=TRACK_LABELS["teas7"],
        lowest_plan_price=_format_price_minor(_lowest_plan_amount_minor()),
        pricing_heading=landing_copy["pricing_heading"].format(
            price=_format_price_minor(_lowest_plan_amount_minor()),
            track_label=TRACK_LABELS["teas7"],
        ),
        pricing_message=config.PRICING_MESSAGE,
        approved_reviews=_approved_reviews(
            "teas7", config.PUBLIC_REVIEW_PREVIEW_COUNT
        ),
        review_track="teas7",
        guarantee_text=config.GUARANTEE_TEXT,
        refund_summary=config.REFUND_SUMMARY,
        feature_depth=_feature_depth_counts("teas7"),
        feature_showcases=_feature_showcase_items("teas7"),
        page_track="teas7", **meta,
    )


@public.get("/hesi-a2")
def hesi_a2():
    blueprint = [
        (subject, question_count, minutes)
        for subject, (question_count, minutes) in config.TRACK_SUBJECT_PRESETS[
            "hesi_a2"
        ].items()
    ]
    subject_names = [subject for subject, _, _ in blueprint]
    if len(subject_names) > 1:
        subject_list = "{}, and {}".format(
            ", ".join(subject_names[:-1]), subject_names[-1]
        )
    else:
        subject_list = ", ".join(subject_names)
    landing_copy = config.HESI_A2_LANDING_COPY
    hesi_catalog = public_test_catalog("hesi_a2").get("hesi_a2")
    faq_items = [
        {"question": question.strip(), "answer": answer.strip()}
        for question, answer in landing_copy["faqs"]
        if question.strip() and answer.strip()
    ]
    meta = page_meta(
        landing_copy["page_title"],
        landing_copy["meta_description"],
        "/hesi-a2",
        {
            "@context": "https://schema.org",
            "@type": "Course",
            "name": "HESI A2 Exam Preparation",
            "provider": {"@type": "Organization", "name": SITE_CONFIG["brand_name"]},
        },
    )
    additional_jsonld = [
        breadcrumb_schema([("Home", "/"), ("HESI A2", "/hesi-a2")])
    ]
    if faq_items:
        additional_jsonld.insert(
            0,
            {
                "@context": "https://schema.org",
                "@type": "FAQPage",
                "mainEntity": [
                    {
                        "@type": "Question",
                        "name": item["question"],
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": item["answer"],
                        },
                    }
                    for item in faq_items
                ],
            },
        )
    meta["additional_jsonld"] = additional_jsonld
    return render_template(
        "public/hesi_a2.html",
        blueprint=blueprint,
        published_tests_by_subject=_published_test_counts_by_subject("hesi_a2"),
        blueprint_source=config.HESI_A2_BLUEPRINT_SOURCE,
        landing_copy=landing_copy,
        hero_lede=landing_copy["hero_lede"].format(subjects=subject_list),
        faq_items=faq_items,
        public_test_catalog={"hesi_a2": hesi_catalog} if hesi_catalog else {},
        hesi_subject_test_catalog=hesi_catalog["subjects"] if hesi_catalog else [],
        free_practice_url=(
            hesi_catalog["diagnostic_url"]
            if hesi_catalog
            else url_for("public.free_practice", track="hesi_a2")
        ),
        pricing_url=url_for("public.pricing", track="hesi_a2"),
        guides=guides_for_track("hesi_a2"),
        plans=PLAN_CATALOG,
        plan_prices=_plan_display_prices(),
        plan_track="hesi_a2",
        track_label=TRACK_LABELS["hesi_a2"],
        lowest_plan_price=_format_price_minor(_lowest_plan_amount_minor()),
        pricing_heading=landing_copy["pricing_heading"].format(
            price=_format_price_minor(_lowest_plan_amount_minor()),
            track_label=TRACK_LABELS["hesi_a2"],
        ),
        pricing_message=config.PRICING_MESSAGE,
        approved_reviews=_approved_reviews(
            "hesi_a2", config.PUBLIC_REVIEW_PREVIEW_COUNT
        ),
        review_track="hesi_a2",
        guarantee_text=config.GUARANTEE_TEXT,
        refund_summary=config.REFUND_SUMMARY,
        feature_depth=_feature_depth_counts("hesi_a2"),
        feature_showcases=_feature_showcase_items("hesi_a2"),
        page_track="hesi_a2",
        **meta,
    )


@public.get("/free-practice")
def free_practice():
    track = request.args.get("track", "")
    if track not in ("", "teas7", "hesi_a2"):
        track = ""
    db = get_db()
    exams = db.execute(
        """SELECT id, track, subject, title, slug, description, duration_minutes,
                  (SELECT COUNT(*) FROM exam_questions eq JOIN questions q ON q.id=eq.question_id
                   WHERE eq.exam_id=exams.id AND q.qa_status='published'
                     AND q.question_type!='hotspot') AS question_count
           FROM exams
           WHERE is_free=1 AND is_published=1
             AND (?='' OR track=?)
           ORDER BY track, subject, ladder_order, title""",
        (track, track),
    ).fetchall()
    grouped = {}
    active_track = signed_in_track()
    for row in exams:
        exam = dict(row)
        exam["links"] = exam_entry_links(exam["id"], exam["track"], active_track)
        exam["sample_slug"] = sample_slug_for_subject(exam["subject"]) if exam["track"] == "teas7" else None
        grouped.setdefault(row["track"], {}).setdefault(row["subject"] or "Practice", []).append(exam)
    test_catalog = public_test_catalog(track or None)
    test_track_labels = [catalog["track_label"] for catalog in test_catalog.values()]
    if test_track_labels:
        if len(test_track_labels) > 1:
            track_list = "{} and {}".format(
                ", ".join(test_track_labels[:-1]), test_track_labels[-1]
            )
        else:
            track_list = test_track_labels[0]
        hero_lede = config.FREE_PRACTICE_HERO_COPY["available"].format(
            tracks=track_list
        )
    else:
        hero_lede = config.FREE_PRACTICE_HERO_COPY["unavailable"]
    meta = page_meta(
        config.FREE_PRACTICE_PAGE_TITLE,
        config.FREE_PRACTICE_PAGE_DESCRIPTION,
        "/free-practice",
    )
    return render_template(
        "public/free_practice.html", track_filter=track, page_track=track,
        grouped_exams=grouped, sample_pages=SAMPLE_PAGES,
        public_test_catalog=test_catalog,
        free_practice_hero_lede=hero_lede,
        flashcard_preview_tracks=_public_flashcard_track_summaries(
            track or None
        ),
        **meta,
    )


def _test_title(track, test_kind, subject=None):
    track_label = TRACK_LABELS[track]
    if test_kind == "subject":
        return "Free {} {} Practice Test".format(track_label, subject)
    if test_kind == "diagnostic":
        return "Free {} Diagnostic".format(track_label)
    return "Free {} Practice Test".format(track_label)


def _test_duration(questions, test_kind):
    if test_kind == "diagnostic":
        return max(0, int(get_public_setting(get_db(), "diagnostic_duration_minutes")))
    exam_durations = {
        question["exam_id"]: question["duration_minutes"]
        for question in questions
    }
    if exam_durations and all(
        value is not None and value > 0 for value in exam_durations.values()
    ):
        return sum(exam_durations.values())
    return 0


def _render_test_landing(track_slug, test_kind, requested_subject_slug=None):
    track = PUBLIC_TRACKS.get(track_slug)
    if not track:
        abort(404)
    track_catalog = public_test_catalog(track).get(track)
    if not track_catalog:
        abort(404)
    subjects = track_catalog["subjects"]
    selected_subject = None
    if test_kind == "subject":
        selected_subject = next(
            (item for item in subjects if item["slug"] == requested_subject_slug), None
        )
        if not selected_subject:
            abort(404)
        subjects = [selected_subject]

    title = _test_title(
        track, test_kind, selected_subject["subject"] if selected_subject else None
    )
    description = (
        "Take a free {} practice test without an account. Submit your answers to see "
        "your score and question explanations.".format(
            "{} {}".format(TRACK_LABELS[track], selected_subject["subject"])
            if selected_subject else TRACK_LABELS[track]
        )
    )
    if test_kind == "diagnostic":
        title = "Free {} Diagnostic".format(TRACK_LABELS[track])
        description = (
            "Try a short free {} diagnostic without an account. Review your strengths "
            "and weak areas by subject after submitting.".format(TRACK_LABELS[track])
        )
    path = request.path
    meta = page_meta(title, description, path)
    selected_subjects = [item["subject"] for item in subjects]
    available_questions = load_public_questions(get_db(), track, selected_subjects)
    if test_kind == "diagnostic":
        diagnostic_setting = (
            "diagnostic_questions_teas7"
            if track == "teas7"
            else "diagnostic_questions_hesi_a2"
        )
        available_questions = diagnostic_question_set(
            available_questions,
            selected_subjects,
            int(get_public_setting(get_db(), diagnostic_setting)),
        )
    question_count = len(available_questions)
    duration_minutes = _test_duration(available_questions, test_kind)
    return render_template(
        "public/free_test_landing.html",
        track=track,
        track_slug=track_slug,
        track_label=TRACK_LABELS[track],
        test_kind=test_kind,
        test_title=title,
        subject=selected_subject,
        subjects=subjects,
        question_count=question_count,
        duration_minutes=duration_minutes,
        timed_by_default=get_public_setting(get_db(), "timed_by_default"),
        hotspot_excluded=True,
        **meta,
    )


@public.get("/free-practice/<track_slug>")
def mixed_free_test(track_slug):
    return _render_test_landing(track_slug, "mixed")


@public.get("/free-practice/<track_slug>/<subject_slug>")
def free_subject_test(track_slug, subject_slug):
    return _render_test_landing(track_slug, "subject", subject_slug)


@public.get("/free-practice/diagnostic/<track_slug>")
def free_diagnostic(track_slug):
    return _render_test_landing(track_slug, "diagnostic")


def _answer_from_form(question):
    question_id = question["id"]
    field_name = "answer_{}".format(question_id)
    question_type = question["question_type"]
    option_keys = {str(option["option_key"]) for option in question["options"]}
    if question_type == "ordered":
        values = [
            request.form.get("{}_{}".format(field_name, position), "").strip()
            for position in range(len(option_keys))
        ]
        selected = [value for value in values if value]
        if not selected:
            return None
        if len(selected) != len(option_keys):
            return None
        if any(value not in option_keys for value in selected) or len(set(selected)) != len(option_keys):
            abort(400)
        return selected

    values = request.form.getlist(field_name)
    if question_type == "sata":
        selected = [value for value in values if value]
        if any(value not in option_keys for value in selected) or len(selected) != len(set(selected)):
            abort(400)
        return sorted(selected) if selected else None
    if question_type == "fill_blank":
        value = values[-1] if values else ""
        if len(value) > 500:
            abort(400)
        return value if value.strip() else None
    if question_type == "mcq":
        value = values[-1] if values else ""
        if not value:
            return None
        if value not in option_keys:
            abort(400)
        return value
    abort(400)


def _decoded(value, fallback=None):
    if value in (None, ""):
        return fallback
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return fallback


def _expected_answer(question):
    expected = _decoded(question["correct_answer_json"])
    if question["question_type"] == "mcq" and isinstance(expected, list):
        return expected[0] if expected else None
    return expected


def _fill_blank_values(question):
    stored = _decoded(question["accepted_text_answers_json"], [])
    tolerance = 1e-9
    if isinstance(stored, dict):
        values = stored.get("answers", [])
        if not isinstance(values, list):
            values = [values] if values not in (None, "") else []
        numeric_value = stored.get("numeric_value")
        if numeric_value not in (None, ""):
            values.append(str(numeric_value))
        numeric_tolerance = stored.get("numeric_tolerance")
        if numeric_tolerance not in (None, ""):
            try:
                tolerance = float(numeric_tolerance)
            except (TypeError, ValueError):
                current_app.logger.error("Invalid numeric tolerance on a public fill-in-the-blank item.")
        return values, tolerance
    return (
        stored if isinstance(stored, list) else [stored] if stored not in (None, "") else [],
        tolerance,
    )


def _attempt_token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _load_public_attempt(token):
    tokens = session.get("public_free_test_tokens", [])
    if not token or not isinstance(tokens, list) or token not in tokens:
        abort(404)
    attempt = get_db().execute(
        "SELECT * FROM public_free_test_attempts WHERE token_hash=?",
        (_attempt_token_hash(token),),
    ).fetchone()
    if not attempt:
        abort(404)
    retention_days = int(get_public_setting(get_db(), "attempt_retention_days"))
    cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat()
    if attempt["created_at"] < cutoff:
        abort(404)
    return attempt


def _attempt_questions(attempt):
    question_ids = _decoded(attempt["question_ids_json"], [])
    subjects = _decoded(attempt["subjects_json"], [])
    all_questions = load_public_questions(
        get_db(), attempt["track"], subjects if subjects else None
    )
    by_id = {question["id"]: question for question in all_questions}
    return [by_id[question_id] for question_id in question_ids if question_id in by_id]


def _test_title_for_attempt(attempt):
    subject = attempt["subject"]
    return _test_title(attempt["track"], attempt["test_kind"], subject)


def _public_image_url(question_id, filename, passage=False):
    endpoint = "public.free_test_passage_image" if passage else "public.free_test_question_image"
    return url_for(endpoint, question_id=question_id, filename=os.path.basename(filename))


def _player_questions(questions):
    result = []
    for item in questions:
        question = {
            key: item.get(key) for key in (
                "id", "subject", "subtopic", "question_type", "stem_html",
                "passage_id", "passage_title", "passage_body", "passage_image_path",
                "passage_image_alt", "passage_image_caption",
                "image_path", "image_alt", "image_caption",
            )
        }
        question["options"] = [
            {
                "option_key": option["option_key"],
                "text_html": option["text_html"],
            }
            for option in item["options"]
        ]
        question["image_url"] = (
            _public_image_url(question["id"], question["image_path"])
            if question_images.question_image_visible(question) else None
        )
        question["passage_image_url"] = (
            _public_image_url(question["id"], question["passage_image_path"], passage=True)
            if question["passage_image_path"] else None
        )
        result.append(question)
    return result


def _render_public_player(attempt, token, error=None):
    questions = _attempt_questions(attempt)
    if not questions:
        abort(404)
    player_questions = _player_questions(questions)
    saved_answers = _decoded(attempt["answers_json"], {})
    for question in player_questions:
        question["saved_answer"] = saved_answers.get(str(question["id"]))
    groups = group_questions_by_passage(player_questions)
    duration_minutes = attempt["duration_minutes"]
    meta = page_meta(
        "{} Free Test — Questions".format(TRACK_LABELS[attempt["track"]]),
        "Answer {} free practice questions, then submit for your score and explanations.".format(
            len(player_questions)
        ),
        "/free-practice/test",
    )
    return render_template(
        "public/free_test_player.html",
        attempt=attempt,
        token=token,
        questions=player_questions,
        groups=groups,
        test_title=_test_title_for_attempt(attempt),
        duration_minutes=duration_minutes,
        error=error,
        **meta,
    )


def _validate_public_answer(question, raw, allow_partial_order=False):
    question_type = question["question_type"]
    option_keys = {str(option["option_key"]) for option in question["options"]}
    if raw in (None, "", []):
        return None
    if question_type == "mcq":
        if not isinstance(raw, str) or raw not in option_keys:
            abort(400)
        return raw
    if question_type == "sata":
        if (
            not isinstance(raw, list)
            or any(not isinstance(key, str) for key in raw)
            or len(raw) != len(set(raw))
            or any(key not in option_keys for key in raw)
        ):
            abort(400)
        return sorted(raw) if raw else None
    if question_type == "fill_blank":
        if not isinstance(raw, str) or len(raw) > 500:
            abort(400)
        return raw if raw.strip() else None
    if question_type == "ordered":
        if not isinstance(raw, list) or any(not isinstance(key, str) for key in raw):
            abort(400)
        selected = [key for key in raw if key]
        if any(key not in option_keys for key in selected) or len(selected) != len(set(selected)):
            abort(400)
        if not selected:
            return None
        if len(selected) != len(option_keys) and not allow_partial_order:
            return None
        return raw if allow_partial_order else selected
    abort(400)


@public.post("/free-practice/save-answer")
@limiter.limit("120 per minute", methods=["POST"])
def save_free_test_answer():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        abort(400)
    token = payload.get("attempt_token")
    attempt = _load_public_attempt(token)
    if attempt["status"] != "in_progress":
        abort(409)
    if attempt["deadline_at"] and datetime.fromisoformat(attempt["deadline_at"]) <= datetime.now(timezone.utc):
        return jsonify(expired=True), 410
    try:
        question_id = int(payload.get("question_id"))
    except (TypeError, ValueError):
        abort(400)
    question = next(
        (item for item in _attempt_questions(attempt) if item["id"] == question_id),
        None,
    )
    if not question:
        abort(404)
    answer = _validate_public_answer(question, payload.get("answer"), allow_partial_order=True)
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    latest = db.execute(
        "SELECT status,answers_json FROM public_free_test_attempts WHERE token_hash=?",
        (_attempt_token_hash(token),),
    ).fetchone()
    if not latest or latest["status"] != "in_progress":
        db.rollback()
        abort(409)
    answers = _decoded(latest["answers_json"], {})
    if answer is None:
        answers.pop(str(question_id), None)
    else:
        answers[str(question_id)] = answer
    db.execute(
        """UPDATE public_free_test_attempts SET answers_json=?
           WHERE token_hash=? AND status='in_progress'""",
        (json.dumps(answers, ensure_ascii=False), _attempt_token_hash(token)),
    )
    db.commit()
    return jsonify(saved=True)


@public.post("/free-practice/start")
@limiter.limit("20 per hour", methods=["POST"])
def start_free_test():
    track_slug = request.form.get("track_slug", "")
    track = PUBLIC_TRACKS.get(track_slug)
    test_kind = request.form.get("test_kind", "")
    if not track or test_kind not in {"subject", "mixed", "diagnostic"}:
        abort(400)
    db = get_db()
    run_free_practice_cleanup(db)
    catalog = public_subject_catalog(db, track).get(track, [])
    if not catalog:
        abort(404)

    subject = None
    if test_kind == "subject":
        selected_slug = request.form.get("subject_slug", "")
        selected = next((item for item in catalog if item["slug"] == selected_slug), None)
        if not selected:
            abort(400)
        subject = selected["subject"]
        selected_subjects = [subject]
    elif test_kind == "mixed":
        available_subjects = [item["subject"] for item in catalog]
        requested_subjects = request.form.getlist("subjects")
        if track == "teas7":
            selected_subjects = available_subjects
        else:
            selected_subjects = [
                item["subject"] for item in catalog
                if item["subject"] in requested_subjects
            ]
            if not selected_subjects:
                abort(400)
    else:
        selected_subjects = [item["subject"] for item in catalog]

    questions = load_public_questions(db, track, selected_subjects)
    if test_kind == "diagnostic":
        setting_key = (
            "diagnostic_questions_teas7"
            if track == "teas7"
            else "diagnostic_questions_hesi_a2"
        )
        count = int(get_public_setting(db, setting_key))
        questions = diagnostic_question_set(questions, selected_subjects, count)
    if not questions:
        abort(404)

    exam_ids = list(dict.fromkeys(question["exam_id"] for question in questions))
    duration = _test_duration(questions, test_kind)
    timed = request.form.get("timed") == "1" and duration > 0
    started = datetime.now(timezone.utc)
    deadline = started + timedelta(minutes=duration) if timed else None
    token = secrets.token_urlsafe(32)
    now = started.isoformat()
    token_hash = _attempt_token_hash(token)
    db.execute("BEGIN IMMEDIATE")
    db.execute(
        """INSERT INTO public_free_test_attempts
           (token_hash,track,test_kind,subject,subjects_json,question_ids_json,exam_ids_json,
            duration_minutes,started_at,deadline_at,status,created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,'in_progress',?)""",
        (
            token_hash, track, test_kind, subject,
            json.dumps(selected_subjects, ensure_ascii=False),
            json.dumps([question["id"] for question in questions]),
            json.dumps(exam_ids),
            duration if timed else None, now, deadline.isoformat() if deadline else None, now,
        ),
    )
    record_started_stat(db, token_hash, track, test_kind, questions, now)
    db.commit()
    tokens = session.get("public_free_test_tokens", [])
    tokens = [value for value in tokens if isinstance(value, str)]
    tokens.append(token)
    session["public_free_test_tokens"] = tokens[-5:]
    session["public_free_test_active_token"] = token
    return redirect(url_for("public.free_test_player"))


@public.get("/free-practice/test")
def free_test_player():
    token = session.get("public_free_test_active_token")
    attempt = _load_public_attempt(token)
    if attempt["status"] == "submitted":
        session["public_free_test_result_token"] = token
        return redirect(url_for("public.free_test_results"))
    return _render_public_player(attempt, token)


@public.post("/free-practice/submit")
@limiter.limit("5 per 10 minutes", methods=["POST"])
def submit_free_test():
    token = request.form.get("attempt_token", "")
    attempt = _load_public_attempt(token)
    if attempt["status"] == "submitted":
        session["public_free_test_result_token"] = token
        return redirect(url_for("public.free_test_results"))
    deadline = datetime.fromisoformat(attempt["deadline_at"]) if attempt["deadline_at"] else None
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    latest = db.execute(
        "SELECT * FROM public_free_test_attempts WHERE token_hash=?",
        (_attempt_token_hash(token),),
    ).fetchone()
    if not latest:
        db.rollback()
        abort(404)
    if latest["status"] != "in_progress":
        db.rollback()
        session["public_free_test_result_token"] = token
        return redirect(url_for("public.free_test_results"))
    now_dt = datetime.now(timezone.utc)
    timed_out = bool(deadline and now_dt >= deadline)
    questions = _attempt_questions(latest)
    if not questions:
        db.rollback()
        abort(404)
    answers = _decoded(latest["answers_json"], {}) if timed_out else {}
    if not timed_out:
        for question in questions:
            answer = _answer_from_form(question)
            if answer is not None:
                answers[str(question["id"])] = answer
    now = now_dt.isoformat()
    scored_attempt = dict(latest)
    scored_attempt["answers_json"] = json.dumps(answers, ensure_ascii=False)
    scored_attempt["submitted_at"] = now
    score = _build_public_result(scored_attempt, questions)
    score_pct = score["percent"] if score["total"] else None
    db.execute(
        """UPDATE public_free_test_attempts
           SET answers_json=?,status='submitted',submitted_at=?,score_pct=?
           WHERE token_hash=? AND status='in_progress'""",
        (json.dumps(answers, ensure_ascii=False), now, score_pct, _attempt_token_hash(token)),
    )
    record_submitted_stat(db, _attempt_token_hash(token), now, score_pct)
    db.commit()
    session["public_free_test_result_token"] = token
    return redirect(url_for("public.free_test_results"))


def _build_public_result(attempt, questions):
    answers = _decoded(attempt["answers_json"], {})
    question_results = []
    subject_scores = {}
    subtopic_scores = {}
    for question in questions:
        selected = answers.get(str(question["id"]))
        expected = _expected_answer(question)
        accepted, tolerance = (
            _fill_blank_values(question)
            if question["question_type"] == "fill_blank"
            else (None, 1e-9)
        )
        grade = grade_question(
            question["question_type"], selected, expected,
            accepted_answers=accepted, tolerance=tolerance,
        )
        options = []
        expected_values = expected if isinstance(expected, list) else [expected]
        correct_keys = {str(value) for value in expected_values if value is not None}
        for option in question["options"]:
            options.append({
                **option,
                "is_correct_choice": str(option["option_key"]) in correct_keys,
                "is_selected_choice": (
                    option["option_key"] in selected
                    if isinstance(selected, list)
                    else selected == option["option_key"]
                ),
            })
        item = {
            **question,
            "options": options,
            "selected_answer": selected,
            "is_answered": selected is not None,
            "is_correct": bool(grade["is_correct"]),
            "correct_answer_html": format_answer(
                question["question_type"], expected, options,
                is_correct_key=True, accepted=accepted, stem=question["stem_html"],
            ),
            "selected_answer_html": format_answer(
                question["question_type"], selected, options,
            ),
            "distractor_notes_html": render_distractor_notes(
                question["distractor_notes_json"],
                question["question_type"],
                expected,
            ),
        }
        question_results.append(item)
        subject_score = subject_scores.setdefault(
            question["subject"], {"subject": question["subject"], "total": 0, "correct": 0}
        )
        subject_score["total"] += 1
        subject_score["correct"] += int(grade["is_correct"])
        if question["subtopic"]:
            subtopic_score = subtopic_scores.setdefault(
                (question["subject"], question["subtopic"]),
                {
                    "subject": question["subject"],
                    "subtopic": question["subtopic"],
                    "total": 0,
                    "correct": 0,
                },
            )
            subtopic_score["total"] += 1
            subtopic_score["correct"] += int(grade["is_correct"])

    grouped = group_questions_by_passage(question_results)
    correct_count = sum(item["is_correct"] for item in question_results)
    total = len(question_results)
    for subject_score in subject_scores.values():
        subject_score["percent"] = round(
            100 * subject_score["correct"] / subject_score["total"]
        ) if subject_score["total"] else 0
    for subtopic_score in subtopic_scores.values():
        subtopic_score["percent"] = round(
            100 * subtopic_score["correct"] / subtopic_score["total"]
        ) if subtopic_score["total"] else 0
    submitted_at = datetime.fromisoformat(attempt["submitted_at"])
    deadline = datetime.fromisoformat(attempt["deadline_at"]) if attempt["deadline_at"] else None
    return {
        "groups": grouped,
        "questions": question_results,
        "correct_count": correct_count,
        "total": total,
        "percent": round(100 * correct_count / total) if total else 0,
        "subject_scores": list(subject_scores.values()),
        "subtopic_scores": list(subtopic_scores.values()),
        "timed_out": bool(deadline and submitted_at > deadline),
    }


def _render_public_results(attempt, token, email_saved=False):
    questions = _attempt_questions(attempt)
    if not questions:
        abort(404)
    result = _build_public_result(attempt, questions)
    catalog = public_test_catalog(attempt["track"]).get(attempt["track"], {})
    subject_urls = {item["subject"]: item["url"] for item in catalog.get("subjects", [])}
    lowest_subject = min(
        result["subject_scores"],
        key=lambda item: (item["percent"], item["subject"].casefold()),
        default=None,
    )
    test_title = _test_title_for_attempt(attempt)
    meta = page_meta(
        "{} Free Test Results".format(TRACK_LABELS[attempt["track"]]),
        "Review your free practice score, subject breakdown, correct answers, and explanations.",
        "/free-practice/results",
    )
    return render_template(
        "public/free_test_results.html",
        attempt=attempt,
        token=token,
        test_title=test_title,
        result=result,
        subject_urls=subject_urls,
        lowest_subject=lowest_subject,
        email_capture_enabled=(
            get_public_setting(get_db(), "email_capture_enabled")
            and bool(get_public_setting(get_db(), "consent_text").strip())
        ),
        email_consent_text=get_public_setting(get_db(), "consent_text"),
        email_saved=email_saved,
        **meta,
    )


@public.get("/free-practice/results")
def free_test_results():
    token = session.get("public_free_test_result_token")
    attempt = _load_public_attempt(token)
    if attempt["status"] != "submitted":
        abort(404)
    saved_hash = session.get("public_diagnostic_email_saved")
    return _render_public_results(
        attempt, token,
        email_saved=saved_hash == _attempt_token_hash(token),
    )


@public.post("/free-practice/diagnostic/email")
@limiter.limit("5 per hour", methods=["POST"])
def save_diagnostic_email():
    if not get_public_setting(get_db(), "email_capture_enabled"):
        abort(404)
    consent_text = get_public_setting(get_db(), "consent_text").strip()
    if not consent_text:
        abort(404)
    token = request.form.get("attempt_token", "")
    attempt = _load_public_attempt(token)
    if attempt["test_kind"] != "diagnostic" or attempt["status"] != "submitted":
        abort(404)
    email = request.form.get("email", "").strip().lower()
    consented = request.form.get("consent") == "1"
    if (
        not consented
        or len(email) > 254
        or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)
    ):
        abort(400)
    now = utcnow()
    get_db().execute(
        """INSERT INTO public_diagnostic_leads
           (email,track,consented_at,created_at,consent_text)
           VALUES (?,?,?,?,?)""",
        (email, attempt["track"], now, now, consent_text),
    )
    get_db().commit()
    session["public_diagnostic_email_saved"] = _attempt_token_hash(token)
    return redirect(url_for("public.free_test_results"))


def _serve_public_question_image(question_id, filename, passage=False):
    if filename != os.path.basename(filename) or filename.startswith("."):
        abort(404)
    row = get_db().execute(
        """SELECT q.image_path,q.image_alt,q.question_type,p.image_path AS passage_image_path
           FROM questions q LEFT JOIN passages p ON p.id=q.passage_id
           WHERE q.id=? AND q.qa_status='published' AND q.question_type!='hotspot'
             AND NOT EXISTS (
               SELECT 1 FROM public_free_practice_exclusions x WHERE x.question_id=q.id
             )
             AND EXISTS (
               SELECT 1 FROM exam_questions eq
               JOIN exams e ON e.id=eq.exam_id
               WHERE eq.question_id=q.id AND e.track=q.track
                 AND e.is_free=1 AND e.is_published=1
             )""",
        (question_id,),
    ).fetchone()
    if not row:
        abort(404)
    path = row["passage_image_path"] if passage else (
        row["image_path"] if question_images.question_image_visible(row) else None
    )
    if not path or os.path.basename(path) != filename:
        abort(404)
    return question_images.serve_image(filename)


@public.get("/free-practice/question-image/<int:question_id>/<path:filename>")
def free_test_question_image(question_id, filename):
    return _serve_public_question_image(question_id, filename)


@public.get("/free-practice/passage-image/<int:question_id>/<path:filename>")
def free_test_passage_image(question_id, filename):
    return _serve_public_question_image(question_id, filename, passage=True)


def quiz_schema(page, path):
    questions = []
    for group in page["groups"]:
        for item in group["questions"]:
            question = {
                "@type": "Question",
                "eduQuestionType": "Multiple choice",
                "name": "Question {}".format(item["number"]),
                "text": item["stem"],
                "encodingFormat": "text/plain",
                "suggestedAnswer": [
                    {"@type": "Answer", "position": index, "encodingFormat": "text/plain", "text": option["text"]}
                    for index, option in enumerate(item["options"]) if option["letter"] != item["answer_letter"]
                ],
                "acceptedAnswer": {
                    "@type": "Answer",
                    "position": "ABCD".index(item["answer_letter"]),
                    "encodingFormat": "text/plain",
                    "text": item["answer"],
                    "answerExplanation": {"@type": "Comment", "text": item["explanation"]},
                },
            }
            questions.append(question)
    return {
        "@context": "https://schema.org",
        "@type": "Quiz",
        "name": page["title"],
        "description": page["description"],
        "url": SITE_CONFIG["canonical_base_url"].rstrip("/") + path,
        "about": {"@type": "Thing", "name": "ATI TEAS 7 " + page["db_subject"]},
        "educationalAlignment": [
            {"@type": "AlignmentObject", "alignmentType": "educationalSubject", "targetName": page["db_subject"]},
        ],
        "hasPart": questions,
    }


@public.get(SAMPLE_PATH_PREFIX + "<slug>")
def sample_questions(slug):
    page = SUBJECT_PAGES_BY_TRACK_AND_SLUG.get(("teas7", slug))
    if page is None:
        abort(404)
    return _render_subject_page(page)


@public.get(HESI_SUBJECT_PATH_PREFIX + "<slug>")
def hesi_subject_page(slug):
    page = SUBJECT_PAGES_BY_TRACK_AND_SLUG.get(("hesi_a2", slug))
    if page is None:
        abort(404)
    return _render_subject_page(page)


def _trim_sample_groups(groups, limit):
    remaining = limit
    trimmed = []
    for group in groups:
        selected = group["questions"][:remaining]
        if selected:
            trimmed.append({**group, "questions": selected})
            remaining -= len(selected)
        if remaining <= 0:
            break
    return trimmed


def _prepare_subject_samples(questions):
    prepared = []
    for number, item in enumerate(questions, start=1):
        question = dict(item)
        question["sample_number"] = number
        expected = _expected_answer(question)
        accepted, _ = (
            _fill_blank_values(question)
            if question["question_type"] == "fill_blank"
            else (None, 1e-9)
        )
        question["correct_answer_html"] = format_answer(
            question["question_type"], expected, question["options"],
            is_correct_key=True, accepted=accepted, stem=question["stem_html"],
        )
        question["distractor_notes_html"] = render_distractor_notes(
            question["distractor_notes_json"],
            question["question_type"],
            expected,
        )
        question["image_url"] = (
            _public_image_url(question["id"], question["image_path"])
            if question_images.question_image_visible(question) else None
        )
        question["passage_image_url"] = (
            _public_image_url(
                question["id"], question["passage_image_path"], passage=True
            )
            if question["passage_image_path"] else None
        )
        prepared.append(question)
    return prepared


def _subject_matches_page(page, subject):
    legacy_slug = sample_slug_for_subject(subject)
    if legacy_slug:
        return legacy_slug == page["slug"]
    return subject_slug(subject) == page["slug"]


def subject_faq_schema(faqs):
    return {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {
                "@type": "Question",
                "name": question,
                "acceptedAnswer": {"@type": "Answer", "text": answer},
            }
            for question, answer in faqs
        ],
    }


def _render_subject_page(page):
    db = get_db()
    limit = int(get_public_setting(db, "subject_page_sample_limit"))
    sample_page = SAMPLE_PAGES.get(page["slug"]) if page["track"] == "teas7" else None
    display_subject = sample_page["subject"] if sample_page else page["subject"]
    if sample_page:
        sample_groups = _trim_sample_groups(sample_page["groups"], limit)
        sample_count = sum(len(group["questions"]) for group in sample_groups)
        topic_values = [
            question.get("topic")
            for group in sample_groups
            for question in group["questions"]
        ]
    else:
        samples = load_public_questions(db, page["track"], [page["subject"]])[:limit]
        samples = _prepare_subject_samples(samples)
        sample_groups = group_questions_by_passage(samples)
        sample_count = len(samples)
        topic_values = [question.get("subtopic") for question in samples]

    topics = []
    for value in topic_values:
        label = plain_text(value)
        if label and label not in topics:
            topics.append(label)

    catalog = public_subject_catalog(db, page["track"]).get(page["track"], [])
    no_account_test = next(
        (item for item in catalog if _subject_matches_page(page, item["subject"])),
        None,
    )
    if no_account_test:
        cta_url = url_for(
            "public.free_subject_test",
            track_slug=page["track_slug"],
            subject_slug=no_account_test["slug"],
        )
        cta_text = "Take the free {} test".format(display_subject)
        cta_note = "No account required."
        cta_login_url = None
    else:
        free_exams = db.execute(
            """SELECT id,subject FROM exams
               WHERE track=? AND is_free=1 AND is_published=1
                 AND exam_kind!='full_simulation'
               ORDER BY exam_kind='free_sample' DESC, ladder_order, id""",
            (page["track"],),
        ).fetchall()
        free_exam = next(
            (
                exam for exam in free_exams
                if _subject_matches_page(page, exam["subject"])
            ),
            None,
        )
        links = exam_entry_links(
            free_exam["id"] if free_exam else None,
            page["track"],
            signed_in_track(),
        )
        cta_url = links["start"]
        cta_login_url = (
            links["login"] if free_exam and not session.get("user_id") else None
        )
        if free_exam:
            cta_text = "Start the free account-based {} test".format(display_subject)
        elif sample_page:
            cta_text = "Take the full free {}-question {} practice test".format(
                page["question_count"], display_subject
            )
        else:
            cta_text = "Create a free {} study account".format(page["track_label"])
        cta_note = (
            "A free account is required for this test."
            if free_exam
            else "A free account can save your study progress."
        )

    faqs = subject_page_faqs(page, sample_count)
    crumbs = [
        ("Home", "/"),
        (page["track_label"], page["track_path"]),
        (page["subject"], page["path"]),
    ]
    schemas = [subject_faq_schema(faqs), breadcrumb_schema(crumbs)]
    if sample_page:
        meta = page_meta(
            page["title"],
            page["description"],
            page["path"],
            quiz_schema({**sample_page, "groups": sample_groups}, page["path"]),
        )
        meta["additional_jsonld"] = schemas
        displayed_page = {
            **sample_page,
            "full_test_count": page["question_count"],
            "minutes": page["minutes"],
            "groups": sample_groups,
        }
    else:
        meta = page_meta(
            page["title"], page["description"], page["path"], schemas[0]
        )
        meta["additional_jsonld"] = [schemas[1]]
        displayed_page = None

    more_subject_pages = [
        other for other in SUBJECT_PAGE_REGISTRY[page["track"]]
        if other["slug"] != page["slug"]
    ]
    flashcard_deck = next(
        (
            deck for deck in _public_flashcard_decks(db, page["track"])
            if _subject_matches_page(page, deck["subject"])
        ),
        None,
    )
    guide_catalog = published_guides()
    related_guide_slugs = list(page["guide_slugs"])
    for guide_slug, guide in guide_catalog.items():
        if any(
            relation.get("track") == page["track"]
            and relation.get("subject") == page["subject"]
            for relation in guide.get("related_subjects", ())
        ):
            related_guide_slugs.append(guide_slug)
    related_guides = [
        (slug, guide_catalog[slug])
        for slug in dict.fromkeys(related_guide_slugs)
        if slug in guide_catalog
    ]
    return render_template(
        "public/sample_questions.html",
        page=displayed_page,
        subject_page=page,
        sample_groups=sample_groups,
        sample_count=sample_count,
        cta_login_url=cta_login_url,
        topics=topics,
        faqs=faqs,
        crumbs=crumbs,
        cta_url=cta_url,
        cta_text=cta_text,
        cta_note=cta_note,
        more_subject_pages=more_subject_pages,
        flashcard_deck_url=flashcard_deck["path"] if flashcard_deck else None,
        related_guides=related_guides,
        free_practice_url=url_for("public.free_practice", track=page["track"]),
        pricing_url=url_for("public.pricing", track=page["track"]),
        page_track=page["track"],
        **meta,
    )


def _public_flashcard_decks(db, track=None):
    track_values = tuple(PUBLIC_TRACKS.values())
    track_clause = ""
    params = list(track_values)
    if track:
        track_clause = "AND track=?"
        params.append(track)
    rows = db.execute(
        """SELECT track,
                  COALESCE(NULLIF(TRIM(subject), ''), 'General') AS subject,
                  COUNT(*) AS card_count
           FROM flashcards
           WHERE is_published=1 AND track IN ({})
             {}
           GROUP BY track, COALESCE(NULLIF(TRIM(subject), ''), 'General')
           ORDER BY track, subject COLLATE NOCASE, subject""".format(
               ",".join("?" for _ in track_values), track_clause
           ),
        params,
    ).fetchall()
    decks = []
    used_slugs = {}
    for row in rows:
        track_slug = next(
            slug for slug, value in PUBLIC_TRACKS.items()
            if value == row["track"]
        )
        subject = row["subject"]
        base_slug = subject_slug(subject) or "subject"
        track_used = used_slugs.setdefault(row["track"], set())
        deck_slug = base_slug
        if deck_slug in track_used:
            suffix = hashlib.sha256(subject.encode("utf-8")).hexdigest()
            length = 8
            deck_slug = "{}-{}".format(base_slug, suffix[:length])
            while deck_slug in track_used:
                length += 2
                deck_slug = "{}-{}".format(base_slug, suffix[:length])
        track_used.add(deck_slug)
        decks.append({
            "track": row["track"],
            "track_slug": track_slug,
            "track_label": TRACK_LABELS.get(row["track"], row["track"]),
            "subject": subject,
            "slug": deck_slug,
            "path": "/flashcards/{}/{}".format(track_slug, deck_slug),
            "card_count": row["card_count"],
        })
    return decks


def _flashcard_collection_schema(name, description, path, decks):
    return {
        "@context": "https://schema.org",
        "@type": "CollectionPage",
        "name": name,
        "description": description,
        "url": _absolute(path),
        "mainEntity": {
            "@type": "ItemList",
            "numberOfItems": len(decks),
            "itemListElement": [
                {
                    "@type": "ListItem",
                    "position": index,
                    "name": deck["subject"],
                    "url": _absolute(deck["path"]),
                }
                for index, deck in enumerate(decks, start=1)
            ],
        },
    }


def _flashcard_breadcrumbs(track=None, subject=None):
    crumbs = [("Home", "/"), ("Flashcard previews", "/flashcards")]
    if track:
        track_slug = next(
            slug for slug, value in PUBLIC_TRACKS.items() if value == track
        )
        track_label = TRACK_LABELS.get(track, track)
        crumbs.append((track_label, "/flashcards/{}".format(track_slug)))
    if subject:
        crumbs.append((subject, request.path))
    return crumbs


def _flashcard_page_title(track_label, subject=None):
    brand_suffix = " | PrepForNursingExams"
    if subject is None:
        title = "{} Flashcard Previews{}".format(track_label, brand_suffix)
    else:
        title = "{} {} Flashcards{}".format(track_label, subject, brand_suffix)
    if len(title) <= 60:
        return title
    suffix = " Flashcards{}".format(brand_suffix)
    prefix = "{} ".format(track_label)
    digest = hashlib.sha256(subject.encode("utf-8")).hexdigest()[:8]
    subject_budget = 60 - len(prefix) - len(suffix) - len(digest) - 1
    shortened = subject[:max(1, subject_budget)].rstrip()
    return "{}{}-{}{}".format(prefix, shortened, digest, suffix)


def _flashcard_description(description, unique_hint=None):
    if len(description) <= 155:
        return description
    suffix = ""
    if unique_hint:
        suffix = " ({})".format(
            hashlib.sha256(unique_hint.encode("utf-8")).hexdigest()[:8]
        )
    available = 155 - len(suffix) - 3
    return description[:available].rsplit(" ", 1)[0].rstrip() + "..." + suffix


@public.get("/flashcards")
def flashcards_index():
    decks = _public_flashcard_decks(get_db())
    tracks = []
    for track_slug, track in PUBLIC_TRACKS.items():
        track_decks = [deck for deck in decks if deck["track"] == track]
        if track_decks:
            tracks.append({
                "track": track,
                "track_slug": track_slug,
                "track_label": TRACK_LABELS.get(track, track),
                "path": "/flashcards/{}".format(track_slug),
                "decks": track_decks,
                "card_count": sum(deck["card_count"] for deck in track_decks),
            })
    title = "Flashcard Previews | PrepForNursingExams"
    description = (
        "Browse published nursing-exam flashcards by track and subject. "
        "Preview up to {} cards in each subject deck.".format(
            config.PUBLIC_FLASHCARD_PREVIEW_COUNT
        )
    )
    crumbs = _flashcard_breadcrumbs()
    meta = page_meta(
        title,
        _flashcard_description(description),
        "/flashcards",
        _flashcard_collection_schema(
            title,
            description,
            "/flashcards",
            [
                {
                    "subject": track["track_label"],
                    "path": track["path"],
                }
                for track in tracks
            ],
        ),
    )
    meta["additional_jsonld"] = [breadcrumb_schema(crumbs)]
    return render_template(
        "public/flashcards/index.html",
        tracks=tracks,
        crumbs=crumbs,
        **meta,
    )


@public.get("/flashcards/<track_slug>")
def flashcards_track(track_slug):
    track = PUBLIC_TRACKS.get(track_slug)
    if track is None:
        abort(404)
    all_decks = _public_flashcard_decks(get_db(), track)
    if not all_decks:
        abort(404)
    track_label = TRACK_LABELS.get(track, track)
    track_card_count = sum(deck["card_count"] for deck in all_decks)
    title = _flashcard_page_title(track_label)
    description = (
        "Browse {} published {} subject deck{} with {} published card{}. "
        "Preview up to {} flashcards per deck."
    ).format(
        len(all_decks),
        track_label,
        "" if len(all_decks) == 1 else "s",
        track_card_count,
        "" if track_card_count == 1 else "s",
        config.PUBLIC_FLASHCARD_PREVIEW_COUNT,
    )
    path = "/flashcards/{}".format(track_slug)
    crumbs = _flashcard_breadcrumbs(track)
    meta = page_meta(
        title,
        _flashcard_description(description),
        path,
        _flashcard_collection_schema(title, description, path, all_decks),
    )
    meta["additional_jsonld"] = [breadcrumb_schema(crumbs)]
    return render_template(
        "public/flashcards/track.html",
        track=track,
        track_slug=track_slug,
        track_label=track_label,
        decks=all_decks,
        card_count=track_card_count,
        crumbs=crumbs,
        free_practice_url=url_for("public.free_practice", track=track),
        pricing_url=url_for("public.pricing", track=track),
        page_track=track,
        **meta,
    )


@public.get("/flashcards/<track_slug>/<deck_slug>")
def flashcard_deck(track_slug, deck_slug):
    track = PUBLIC_TRACKS.get(track_slug)
    if track is None:
        abort(404)
    db = get_db()
    deck = next(
        (
            item for item in _public_flashcard_decks(db, track)
            if item["slug"] == deck_slug
        ),
        None,
    )
    if deck is None:
        abort(404)
    preview_limit = config.PUBLIC_FLASHCARD_PREVIEW_COUNT
    cards = db.execute(
        """SELECT front_html, back_html, mnemonic
           FROM flashcards
           WHERE track=? AND is_published=1
             AND COALESCE(NULLIF(TRIM(subject), ''), 'General')=?
           ORDER BY COALESCE(subtopic, '') COLLATE NOCASE, id
           LIMIT ?""",
        (track, deck["subject"], preview_limit),
    ).fetchall()
    title = _flashcard_page_title(deck["track_label"], deck["subject"])
    description = (
        "Browse {} published {} {} flashcard{}. Preview up to {} cards "
        "with answers and memory cues."
    ).format(
        deck["card_count"],
        deck["track_label"],
        deck["subject"],
        "" if deck["card_count"] == 1 else "s",
        preview_limit,
    )
    path = deck["path"]
    crumbs = _flashcard_breadcrumbs(track, deck["subject"])
    schema = {
        "@context": "https://schema.org",
        "@type": "CollectionPage",
        "name": title,
        "description": description,
        "url": _absolute(path),
        "about": {"@type": "Thing", "name": deck["subject"]},
        "mainEntity": {
            "@type": "ItemList",
            "numberOfItems": deck["card_count"],
        },
    }
    meta = page_meta(
        title,
        _flashcard_description(description, deck["slug"]),
        path,
        schema,
    )
    meta["additional_jsonld"] = [breadcrumb_schema(crumbs)]
    return render_template(
        "public/flashcards/deck.html",
        deck=deck,
        cards=cards,
        preview_limit=preview_limit,
        additional_count=deck["card_count"] - len(cards),
        crumbs=crumbs,
        free_practice_url=url_for("public.free_practice", track=track),
        pricing_url=url_for("public.pricing", track=track),
        signup_url=url_for("auth.register", track=track),
        page_track=track,
        **meta,
    )


def _absolute(path):
    return SITE_CONFIG["canonical_base_url"].rstrip("/") + path


def breadcrumb_schema(crumbs):
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": index, "name": name, "item": _absolute(path)}
            for index, (name, path) in enumerate(crumbs, start=1)
        ],
    }


@public.get(GUIDES_PATH)
def guides_index():
    title = "TEAS 7 & HESI A2 Study Guides | PrepForNursingExams"
    description = "Study guides for TEAS 7 and HESI A2 scores, study plans, subject topics, and exam comparisons."
    selected_track = request.args.get("track", "")
    if selected_track not in GUIDE_TRACKS:
        selected_track = ""
    all_guides = published_guides()
    visible_guides = (
        guides_for_track(selected_track) if selected_track else all_guides
    )
    crumbs = [("Home", "/"), ("Study Guides", GUIDES_PATH)]
    schema = [
        {
            "@context": "https://schema.org",
            "@type": "CollectionPage",
            "name": title,
            "description": description,
            "url": _absolute(GUIDES_PATH),
            "hasPart": [
                {"@type": "Article", "headline": guide["heading"], "url": _absolute(GUIDES_PATH + "/" + slug)}
                for slug, guide in visible_guides.items()
            ],
        },
        breadcrumb_schema(crumbs),
    ]
    meta = page_meta(title, description, GUIDES_PATH, schema)
    return render_template(
        "public/guides/index.html",
        guides=visible_guides,
        selected_track=selected_track,
        crumbs=crumbs,
        sample_pages=SAMPLE_PAGES,
        **meta
    )


@public.get(GUIDES_PATH + "/<slug>")
def guide(slug):
    article = GUIDES.get(slug)
    if article is None or not is_published_guide(article):
        abort(404)
    path = GUIDES_PATH + "/" + slug
    crumbs = [("Home", "/"), ("Study Guides", GUIDES_PATH), (article["short_title"], path)]
    organization = {"@type": "Organization", "name": SITE_CONFIG["brand_name"], "url": SITE_CONFIG["canonical_base_url"]}
    article_tracks = article.get("tracks", GUIDE_TRACKS)
    related_guides = {}
    for track in article_tracks:
        related_guides.update(guides_for_track(track))
    related_guides.pop(slug, None)
    schema = [
        {
            "@context": "https://schema.org",
            "@type": "Article",
            "headline": article["heading"],
            "description": article["description"],
            "datePublished": article["published"],
            "dateModified": article["modified"],
            "author": organization,
            "publisher": dict(organization, logo={"@type": "ImageObject", "url": _absolute("/static/img/logo-mark.png")}),
            "image": _absolute("/static/img/og-share.png"),
            "mainEntityOfPage": {"@type": "WebPage", "@id": _absolute(path)},
            **(
                {"reviewedBy": {"@type": "Person", "name": article["reviewer"]}}
                if article.get("reviewer")
                else {}
            ),
        },
        breadcrumb_schema(crumbs),
    ]
    meta = page_meta(article["title"], article["description"], path, schema)
    subject_pages = {
        (page["track"], page["subject"]): page
        for pages in SUBJECT_PAGE_REGISTRY.values()
        for page in pages
    }
    related_subject_links = []
    for relation in article.get("related_subjects", ()):
        page = subject_pages.get((relation.get("track"), relation.get("subject")))
        if page:
            related_subject_links.append({
                "label": relation.get("label", "{} practice questions".format(page["subject"])),
                "url": page["path"],
            })
    catalogs = public_test_catalog()
    related_test_links = []
    for relation in article.get("related_free_tests", ()):
        catalog = catalogs.get(relation.get("track"))
        if not catalog:
            continue
        kind = relation.get("kind")
        if kind in ("diagnostic", "mixed"):
            related_test_links.append({
                "label": relation.get(
                    "label",
                    "Free {} {}".format(catalog["track_label"], kind),
                ),
                "url": catalog["diagnostic_url"] if kind == "diagnostic" else catalog["mixed_url"],
            })
        elif kind == "subject":
            test_subject = next(
                (
                    subject for subject in catalog["subjects"]
                    if subject["subject"] == relation.get("subject")
                ),
                None,
            )
            if test_subject:
                related_test_links.append({
                    "label": relation.get(
                        "label",
                        "Free {} {} test".format(
                            catalog["track_label"], test_subject["subject"]
                        ),
                    ),
                    "url": test_subject["url"],
                })
    return render_template(
        "public/guides/{}.html".format(article.get("template", slug)),
        slug=slug,
        guide=article,
        guides=related_guides,
        related_subject_links=related_subject_links,
        related_test_links=related_test_links,
        crumbs=crumbs,
        sample_pages=SAMPLE_PAGES,
        **meta
    )


@public.get("/pricing")
def pricing():
    requested_track = request.args.get("track", "")
    page_track = requested_track if requested_track in ("teas7", "hesi_a2") else ""
    selected_track = requested_track or "teas7"
    if selected_track not in ("teas7", "hesi_a2"):
        selected_track = "teas7"
    meta = page_meta(
        "TEAS 7 & HESI A2 Practice Test Pricing | One-Time Plans",
        "One-time TEAS 7 and HESI A2 plans starting at ${}. No subscription or auto-renewal.".format(
            _format_price_minor(_lowest_plan_amount_minor())
        ),
        "/pricing",
    )
    pricing_user = None
    if session.get("user_id"):
        pricing_user = get_db().execute(
            "SELECT id,role FROM users WHERE id=? AND is_active=1",
            (session["user_id"],),
        ).fetchone()
    return render_template(
        "public/pricing.html",
        plans=PLAN_CATALOG,
        plan_prices=_plan_display_prices(),
        selected_track=selected_track,
        page_track=page_track,
        pricing_user=pricing_user,
        checkout_configured=bool(current_app.config.get("PAYSTACK_SECRET_KEY")),
        pricing_context=True,
        pricing_message=config.PRICING_MESSAGE,
        guarantee_text=config.GUARANTEE_TEXT,
        refund_summary=config.REFUND_SUMMARY,
        **meta,
    )


@public.get("/reviews")
def reviews():
    track = request.args.get("track", "")
    if track not in ("", "teas7", "hesi_a2"):
        track = ""
    db = get_db()
    rows = db.execute(
        """SELECT display_name, track, rating, score_achieved, quote, approved_at
           FROM student_reviews
           WHERE status='approved' AND (?='' OR track=?)
           ORDER BY approved_at DESC, id DESC""",
        (track, track),
    ).fetchall()
    meta = page_meta(
        "Student Reviews | PrepForNursingExams",
        "Read approved student feedback about PrepForNursingExams study resources.",
        "/reviews",
    )
    return render_template("public/reviews.html", track_filter=track, reviews=rows, **meta)


@public.get("/faq")
def faq():
    grouped = {}
    for category, question, answer in FAQS:
        if question == "Are plans subscriptions?":
            answer = "No. Plans are one-time purchases: {}. There is no auto-renewal.".format(
                _plan_price_summary()
            )
        grouped.setdefault(category, []).append({"question": question, "answer": answer})
    faq_schema = {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {"@type": "Question", "name": item["question"], "acceptedAnswer": {"@type": "Answer", "text": item["answer"]}}
            for entries in grouped.values() for item in entries
        ],
    }
    meta = page_meta(
        "Frequently Asked Questions | PrepForNursingExams",
        "Answers about ATI TEAS 7 and HESI A2 practice, one-time plans, account access, and technical support.",
        "/faq",
        faq_schema,
    )
    return render_template("public/faq.html", faq_categories=grouped, **meta)


@public.get("/about")
def about():
    meta = page_meta(
        "About PrepForNursingExams",
        "Learn about our mission to make nursing entrance exam preparation more structured, clear, and useful.",
        "/about",
    )
    return render_template(
        "public/about.html",
        question_review_text=config.QUESTION_REVIEW_TEXT,
        **meta,
    )


@public.route("/contact", methods=["GET", "POST"])
@limiter.limit("5 per 10 minutes", methods=["POST"])
def contact():
    error = None
    sent = False
    values = {"name": "", "email": "", "track": "", "subject": "", "message": ""}
    if request.method == "POST":
        values = {key: request.form.get(key, "").strip() for key in values}
        honeypot = request.form.get("website", "").strip()
        if not values["name"] or not values["email"] or not values["message"]:
            error = "Please complete your name, email, and message."
        elif len(values["name"]) > 120 or len(values["email"]) > 254 or len(values["message"]) > 10000:
            error = "Please shorten the information in one or more fields."
        elif not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", values["email"]):
            error = "Please enter a valid email address."
        else:
            get_db().execute(
                """INSERT INTO support_messages
                   (name,email,track,subject,message,honeypot_triggered,status,created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (values["name"], values["email"], values["track"] or None,
                 values["subject"] or None, values["message"], 1 if honeypot else 0,
                 "new", utcnow()),
            )
            get_db().commit()
            sent = True
            values = {"name": "", "email": "", "track": "", "subject": "", "message": ""}
    meta = page_meta(
        "Contact Support | PrepForNursingExams",
        "Contact PrepForNursingExams support for account, study, or billing assistance.",
        "/contact",
    )
    return render_template("public/contact.html", error=error, sent=sent, values=values, **meta)


@public.get("/terms")
@public.get("/privacy")
@public.get("/refund-policy")
@public.get("/copyright")
def legal():
    slug = request.path.strip("/")
    page = LEGAL_CONTENT[slug]
    meta = page_meta(
        "{} | PrepForNursingExams".format(page["title"]),
        "{} for PrepForNursingExams.".format(page["title"]),
        "/" + slug,
    )
    return render_template("public/legal.html", legal_page=page, **meta)


@public.get("/sitemap.xml")
def sitemap():
    paths = [
        "/", "/teas-7", "/hesi-a2", "/free-practice", "/pricing",
        "/reviews", "/faq", "/about", "/contact", "/terms", "/privacy",
        "/refund-policy", "/copyright",
    ]
    paths += [SAMPLE_PATH_PREFIX + slug for slug in SAMPLE_PAGES]
    guide_catalog = published_guides()
    paths += [GUIDES_PATH] + [GUIDES_PATH + "/" + slug for slug in guide_catalog]
    for catalog in public_test_catalog().values():
        paths.extend((catalog["mixed_url"], catalog["diagnostic_url"]))
        paths.extend(subject["url"] for subject in catalog["subjects"])
    all_subject_pages = [
        page
        for pages in SUBJECT_PAGE_REGISTRY.values()
        for page in pages
    ]
    paths.extend(page["path"] for page in all_subject_pages)
    paths.append("/flashcards")
    flashcard_decks = _public_flashcard_decks(get_db())
    for track_slug, track in PUBLIC_TRACKS.items():
        if any(deck["track"] == track for deck in flashcard_decks):
            paths.append("/flashcards/{}".format(track_slug))
    paths.extend(deck["path"] for deck in flashcard_decks)
    paths = list(dict.fromkeys(paths))
    lastmods = {
        page["path"]: page["updated_iso"]
        for page in all_subject_pages
        if page["updated_iso"]
    }
    lastmods.update({
        GUIDES_PATH + "/" + slug: guide["modified"]
        for slug, guide in guide_catalog.items()
        if guide.get("modified")
    })
    base = SITE_CONFIG["canonical_base_url"].rstrip("/")
    body = render_template(
        "public/sitemap.xml", paths=paths, base=base, lastmods=lastmods
    )
    response = make_response(body)
    response.headers["Content-Type"] = "application/xml; charset=utf-8"
    return response


@public.get("/robots.txt")
def robots():
    body = """User-agent: *
Allow: /
Disallow: /admin
Disallow: /examiner
Disallow: /student
Disallow: /api
Disallow: /webhooks
Disallow: /billing

Sitemap: {}/sitemap.xml
""".format(SITE_CONFIG["canonical_base_url"].rstrip("/"))
    return current_app.response_class(body, mimetype="text/plain")
