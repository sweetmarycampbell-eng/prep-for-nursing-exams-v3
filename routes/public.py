import re
from urllib.parse import urljoin

from flask import Blueprint, abort, current_app, make_response, render_template, request, session, url_for

from config import PLAN_CATALOG, SITE_CONFIG
from db import get_db, utcnow
from exam_redirects import exam_entry_links, signed_in_track
from extensions import limiter
from guides import GUIDES, GUIDES_PATH
from sample_questions import SAMPLE_PAGES, SAMPLE_PATH_PREFIX, sample_slug_for_subject

public = Blueprint("public", __name__)

FAQS = [
    ("Getting Started", "What is PrepForNursingExams?", "PrepForNursingExams is an independent study platform for ATI TEAS 7 and HESI A2 preparation, with structured practice, explanations, and study tools."),
    ("Getting Started", "Can I try questions before choosing a plan?", "Yes. Visit Free Practice to see published free sample exams. A free account is required to save scores and track weak subtopics."),
    ("Getting Started", "Do I need to choose one exam track?", "Choose ATI TEAS 7 or HESI A2 based on your program’s requirements. Access is organized by track."),
    ("TEAS 7 & HESI A2", "How is TEAS 7 practice organized?", "TEAS 7 preparation is organized into Reading, Mathematics, Science, and English & Language Usage, with multiple practice tests per subject and a locked four-section simulator."),
    ("TEAS 7 & HESI A2", "Can I choose HESI A2 subjects?", "Yes. HESI A2 preparation supports customizable required subjects so you can focus on the sections your program requires."),
    ("TEAS 7 & HESI A2", "What question formats are supported?", "Practice supports multiple choice, select-all-that-apply, fill-in-the-blank, ordered response, and hotspot questions."),
    ("Billing & Access", "Are plans subscriptions?", "No. Plans are one-time purchases: $59 for 30 days, $89 for 60 days, or $139 for 90 days. There is no auto-renewal."),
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
    return render_template("public/home.html", sample_pages=SAMPLE_PAGES, **meta)


@public.get("/teas-7")
def teas7():
    blueprint = [
        ("Reading", 45, 55),
        ("Mathematics", 38, 57),
        ("Science", 50, 60),
        ("English & Language Usage", 37, 37),
    ]
    meta = page_meta(
        "ATI TEAS 7 Practice Tests & Prep | PrepForNursingExams",
        "Take an ATI TEAS practice test for Reading, Math, Science, or English. Start free, review clear explanations, and build toward a full simulation.",
        "/teas-7",
        {"@context": "https://schema.org", "@type": "Course", "name": "ATI TEAS 7 Exam Preparation", "provider": {"@type": "Organization", "name": SITE_CONFIG["brand_name"]}},
    )
    return render_template(
        "public/teas7.html", blueprint=blueprint, sample_pages=SAMPLE_PAGES,
        guides=GUIDES, page_track="teas7", **meta,
    )


@public.get("/hesi-a2")
def hesi_a2():
    blueprint = [
        ("Math", 50, 50), ("Reading", 47, 60), ("Vocabulary", 50, 50),
        ("Grammar", 50, 50), ("Biology", 25, 25), ("Chemistry", 25, 25),
        ("Anatomy & Physiology", 25, 25), ("Physics", 25, 25),
    ]
    meta = page_meta(
        "HESI A2 Practice Tests & Prep | PrepForNursingExams",
        "HESI A2 practice tests for the subjects your program requires. Choose your sections, review clear explanations, and retake tests as you study.",
        "/hesi-a2",
        {"@context": "https://schema.org", "@type": "Course", "name": "HESI A2 Exam Preparation", "provider": {"@type": "Organization", "name": SITE_CONFIG["brand_name"]}},
    )
    return render_template("public/hesi_a2.html", blueprint=blueprint, page_track="hesi_a2", **meta)


@public.get("/free-practice")
def free_practice():
    track = request.args.get("track", "")
    if track not in ("", "teas7", "hesi_a2"):
        track = ""
    db = get_db()
    exams = db.execute(
        """SELECT id, track, subject, title, slug, description, duration_minutes,
                  (SELECT COUNT(*) FROM exam_questions eq WHERE eq.exam_id=exams.id) AS question_count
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
    meta = page_meta(
        "Free TEAS 7 Practice Tests & Questions | PrepForNursingExams",
        "Start your nursing entrance exam practice free. Try TEAS 7 sample questions with answers or take a full free TEAS 7 practice test with an account.",
        "/free-practice",
    )
    return render_template(
        "public/free_practice.html", track_filter=track, page_track=track,
        grouped_exams=grouped, sample_pages=SAMPLE_PAGES, **meta,
    )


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
    page = SAMPLE_PAGES.get(slug)
    if page is None:
        abort(404)
    path = SAMPLE_PATH_PREFIX + slug
    meta = page_meta(page["title"], page["description"], path, quiz_schema(page, path))
    free_exams = get_db().execute(
        """SELECT id, subject FROM exams
           WHERE track='teas7' AND is_free=1 AND is_published=1 AND exam_kind!='full_simulation'
           ORDER BY exam_kind='free_sample' DESC, ladder_order, id"""
    ).fetchall()
    exam_id = next((row["id"] for row in free_exams if sample_slug_for_subject(row["subject"]) == slug), None)
    links = exam_entry_links(exam_id, "teas7", signed_in_track())
    return render_template(
        "public/sample_questions.html", slug=slug, page=page,
        sample_pages=SAMPLE_PAGES, links=links, page_track="teas7", **meta,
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
    description = "Plain-language guides for nursing applicants: TEAS 7 score requirements, how to study for the TEAS 7, and how the TEAS compares with the HESI A2."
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
                for slug, guide in GUIDES.items()
            ],
        },
        breadcrumb_schema(crumbs),
    ]
    meta = page_meta(title, description, GUIDES_PATH, schema)
    return render_template("public/guides/index.html", guides=GUIDES, crumbs=crumbs, sample_pages=SAMPLE_PAGES, **meta)


@public.get(GUIDES_PATH + "/<slug>")
def guide(slug):
    article = GUIDES.get(slug)
    if article is None:
        abort(404)
    path = GUIDES_PATH + "/" + slug
    crumbs = [("Home", "/"), ("Study Guides", GUIDES_PATH), (article["short_title"], path)]
    organization = {"@type": "Organization", "name": SITE_CONFIG["brand_name"], "url": SITE_CONFIG["canonical_base_url"]}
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
        },
        breadcrumb_schema(crumbs),
    ]
    meta = page_meta(article["title"], article["description"], path, schema)
    return render_template(
        "public/guides/{}.html".format(slug), slug=slug, guide=article, guides=GUIDES,
        crumbs=crumbs, sample_pages=SAMPLE_PAGES, **meta,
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
        "One-time pricing for TEAS 7 or HESI A2 practice tests: 30, 60, or 90 days of access from $59. No subscription and no auto-renewal.",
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
        selected_track=selected_track,
        page_track=page_track,
        pricing_user=pricing_user,
        checkout_configured=bool(current_app.config.get("PAYSTACK_SECRET_KEY")),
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
    return render_template("public/about.html", **meta)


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
    paths += [GUIDES_PATH] + [GUIDES_PATH + "/" + slug for slug in GUIDES]
    base = SITE_CONFIG["canonical_base_url"].rstrip("/")
    body = render_template("public/sitemap.xml", paths=paths, base=base, updated=SITE_CONFIG["last_updated"])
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
