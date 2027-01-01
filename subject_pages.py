"""Registry and draft copy for the public track/subject landing pages."""

from config import TRACK_SUBJECT_PRESETS
from exam_display import TRACK_LABELS
from public_free_tests import PUBLIC_TRACKS, subject_slug
from sample_questions import SAMPLE_PAGES, SAMPLE_PATH_PREFIX, sample_slug_for_subject

HESI_SUBJECT_PATH_PREFIX = "/hesi-a2-practice-questions/"

# Draft copy for owner review. Topic labels are populated from existing sample
# question metadata rather than inferred here.
DRAFT_INTROS = {
    "teas7": (
        "Explore the {subject} practice examples on this page. Use the planning "
        "reference below and ATI's official resources to confirm current exam details."
    ),
    "hesi_a2": (
        "HESI A2 subject requirements vary by program. Use this page to review "
        "{subject} practice options, then confirm your required subjects with your school."
    ),
}

DRAFT_FAQ_ANSWERS = {
    "planning": (
        "The current planning reference is {question_count} questions in "
        "{minutes} minutes.{hesi_note}"
    ),
    "no_samples": (
        "This page only includes questions from free, published material. "
        "No sample questions are currently available for this subject; check Free Practice for current options."
    ),
    "review": (
        "Open the “Show answer” control under a sample question to see its answer and explanation."
    ),
    "hesi_subjects": (
        "No. Programs can choose which HESI A2 subjects they require. Confirm your subject list with your school."
    ),
}

TRACK_SOURCES = {
    "teas7": [
        (
            "ATI: TEAS Exam Details",
            "https://www.atitesting.com/teas/exam-details",
        ),
        (
            "ATI Help Center: What is on the ATI TEAS Version 7?",
            "https://help.atitesting.com/what-is-on-the-ati-teas-version-7/",
        ),
    ],
    "hesi_a2": [
        (
            "Elsevier: Admission Assessment Exam Review, 6th edition",
            "https://shop.elsevier.com/books/admission-assessment-exam-review/hesi/978-0-443-11409-0",
        ),
    ],
}

TRACK_GUIDES = {
    "teas7": (
        "teas-7-score-requirements",
        "how-to-study-for-the-teas-7",
        "teas-vs-hesi-a2",
    ),
    "hesi_a2": ("teas-vs-hesi-a2",),
}


def _sample_slug(track, subject):
    if track == "teas7":
        legacy_slug = sample_slug_for_subject(subject)
        if legacy_slug in SAMPLE_PAGES:
            return legacy_slug
    return subject_slug(subject)


def build_subject_page_registry():
    track_slugs = {track: slug for slug, track in PUBLIC_TRACKS.items()}
    registry = {}
    for track, subjects in TRACK_SUBJECT_PRESETS.items():
        page_track_slug = track_slugs.get(track)
        if not page_track_slug:
            continue
        pages = []
        for subject, (question_count, minutes) in subjects.items():
            slug = _sample_slug(track, subject)
            sample = SAMPLE_PAGES.get(slug) if track == "teas7" else None
            path = (
                SAMPLE_PATH_PREFIX + slug
                if track == "teas7"
                else HESI_SUBJECT_PATH_PREFIX + slug
            )
            track_path = "/teas-7" if track == "teas7" else "/hesi-a2"
            if sample:
                title = sample["title"]
                description = sample["description"]
                intro = sample["intro"]
            else:
                if track == "hesi_a2":
                    title = "Free HESI A2 {} Practice Questions".format(subject)
                    description = (
                        "Explore {} HESI A2 practice questions, answers, and explanations. "
                        "Subject requirements vary by program."
                    ).format(subject)
                else:
                    title = "Free TEAS 7 {} Practice Questions".format(subject)
                    description = (
                        "Explore {} TEAS 7 practice questions, answers, and explanations "
                        "with links to free practice."
                    ).format(subject)
                intro = DRAFT_INTROS[track].format(subject=subject)
            pages.append({
                "track": track,
                "track_slug": page_track_slug,
                "track_label": TRACK_LABELS[track],
                "track_path": track_path,
                "track_css_class": "teas" if track == "teas7" else "hesi",
                "subject": subject,
                "slug": slug,
                "path": path,
                "title": title,
                "description": description,
                "intro": intro,
                "question_count": question_count,
                "minutes": minutes,
                "is_hesi": track == "hesi_a2",
                "guide_slugs": TRACK_GUIDES.get(track, ()),
                "sources": TRACK_SOURCES.get(track, ()),
                "updated_label": "",
                "updated_iso": "",
            })
        registry[track] = pages
    return registry


SUBJECT_PAGE_REGISTRY = build_subject_page_registry()
SUBJECT_PAGES_BY_TRACK_AND_SLUG = {
    (page["track"], page["slug"]): page
    for pages in SUBJECT_PAGE_REGISTRY.values()
    for page in pages
}


def subject_page_faqs(page, sample_count):
    hesi_note = (
        " Your program determines which HESI A2 subjects you need."
        if page["is_hesi"]
        else ""
    )
    faqs = [
        (
            "How many questions and how much time are listed for {}?".format(
                page["subject"]
            ),
            DRAFT_FAQ_ANSWERS["planning"].format(
                question_count=page["question_count"],
                minutes=page["minutes"],
                hesi_note=hesi_note,
            ),
        ),
    ]
    if sample_count:
        faqs.append((
            "Are the sample questions free?",
            "Yes. This page shows up to {} free sample question{} with answers and explanations.".format(
                sample_count, "" if sample_count == 1 else "s"
            ),
        ))
    else:
        faqs.append((
            "Are sample questions available for this subject?",
            DRAFT_FAQ_ANSWERS["no_samples"],
        ))
    faqs.append((
        "How do I review an answer?",
        DRAFT_FAQ_ANSWERS["review"],
    ))
    if page["is_hesi"]:
        faqs.append((
            "Do all programs require the same HESI A2 subjects?",
            DRAFT_FAQ_ANSWERS["hesi_subjects"],
        ))
    return faqs
