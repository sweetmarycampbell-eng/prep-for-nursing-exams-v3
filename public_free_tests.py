"""Database-backed question selection for anonymous free practice tests."""
import re
import unicodedata

from config import TRACK_SUBJECT_PRESETS

PUBLIC_TRACKS = {
    "teas-7": "teas7",
    "hesi-a2": "hesi_a2",
}
SUPPORTED_QUESTION_TYPES = ("mcq", "sata", "fill_blank", "ordered")


def subject_slug(subject):
    normalized = unicodedata.normalize("NFKD", subject or "")
    normalized = normalized.encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", "-", normalized).strip("-")


def public_subject_catalog(db, track=None):
    params = []
    track_clause = ""
    if track:
        track_clause = "AND e.track=?"
        params.append(track)
    placeholders = ",".join("?" for _ in SUPPORTED_QUESTION_TYPES)
    rows = db.execute(
        f"""SELECT e.track,q.subject,COUNT(DISTINCT q.id) AS question_count
            FROM exams e
            JOIN exam_questions eq ON eq.exam_id=e.id
            JOIN questions q ON q.id=eq.question_id
            WHERE e.is_free=1 AND e.is_published=1
              AND q.track=e.track AND q.qa_status='published'
              AND q.question_type IN ({placeholders})
              AND NOT EXISTS (
                SELECT 1 FROM public_free_practice_exclusions x WHERE x.question_id=q.id
              )
              {track_clause}
            GROUP BY e.track,q.subject
            ORDER BY e.track,q.subject COLLATE NOCASE""",
        (*SUPPORTED_QUESTION_TYPES, *params),
    ).fetchall()
    grouped = {}
    for row in rows:
        grouped.setdefault(row["track"], []).append({
            "subject": row["subject"],
            "slug": subject_slug(row["subject"]),
            "question_count": row["question_count"],
        })
    for track_key, subjects in grouped.items():
        configured = list(TRACK_SUBJECT_PRESETS.get(track_key, {}))
        positions = {subject: index for index, subject in enumerate(configured)}
        subjects.sort(key=lambda item: (
            positions.get(item["subject"], len(positions)),
            item["subject"].casefold(),
        ))
    return grouped


def load_public_questions(db, track, subjects=None):
    placeholders = ",".join("?" for _ in SUPPORTED_QUESTION_TYPES)
    subject_clause = ""
    params = [track, *SUPPORTED_QUESTION_TYPES]
    if subjects:
        subject_placeholders = ",".join("?" for _ in subjects)
        subject_clause = f"AND q.subject IN ({subject_placeholders})"
        params.extend(subjects)
    rows = db.execute(
        f"""SELECT q.id,q.track,q.subject,q.subtopic,q.question_type,q.stem_html,
                   q.passage_id,q.image_path,q.image_alt,q.image_caption,
                   q.correct_answer_json,q.accepted_text_answers_json,
                   q.rationale_concept,q.rationale_steps,q.distractor_notes_json,q.mnemonic,
                   p.title AS passage_title,p.body_html AS passage_body,
                   p.image_path AS passage_image_path,p.image_alt AS passage_image_alt,
                   p.image_caption AS passage_image_caption,
                   e.id AS exam_id,e.title AS exam_title,e.ladder_order,
                   e.duration_minutes,e.negative_marking_ratio,
                   COALESCE(s.section_order,1) AS section_order,
                   eq.question_order,eq.points,eq.id AS link_id
            FROM exams e
            JOIN exam_questions eq ON eq.exam_id=e.id
            JOIN questions q ON q.id=eq.question_id
            LEFT JOIN exam_sections s ON s.id=eq.section_id
            LEFT JOIN passages p ON p.id=q.passage_id
            WHERE e.track=? AND e.is_free=1 AND e.is_published=1
              AND q.track=e.track AND q.qa_status='published'
              AND q.question_type IN ({placeholders})
              AND NOT EXISTS (
                SELECT 1 FROM public_free_practice_exclusions x WHERE x.question_id=q.id
              )
              {subject_clause}
            ORDER BY e.ladder_order,e.id,COALESCE(s.section_order,1),eq.question_order,eq.id""",
        params,
    ).fetchall()

    configured = list(TRACK_SUBJECT_PRESETS.get(track, {}))
    subject_positions = {subject: index for index, subject in enumerate(configured)}
    all_subjects = sorted({row["subject"] for row in rows}, key=lambda subject: (
        subject_positions.get(subject, len(subject_positions)),
        subject.casefold(),
    ))
    positions = {subject: index for index, subject in enumerate(all_subjects)}
    ordered = sorted(rows, key=lambda row: (
        positions.get(row["subject"], len(positions)),
        row["ladder_order"] if row["ladder_order"] is not None else 2**31,
        row["exam_id"],
        row["section_order"],
        row["question_order"],
        row["link_id"],
    ))

    questions = []
    seen = set()
    for row in ordered:
        if row["id"] in seen:
            continue
        seen.add(row["id"])
        questions.append(dict(row))
    if not questions:
        return []

    question_ids = [question["id"] for question in questions]
    option_placeholders = ",".join("?" for _ in question_ids)
    option_rows = db.execute(
        f"""SELECT question_id,option_key,text_html,is_correct,correct_order,
                   distractor_rationale,sort_order
            FROM options WHERE question_id IN ({option_placeholders})
            ORDER BY question_id,sort_order,id""",
        question_ids,
    ).fetchall()
    options = {question_id: [] for question_id in question_ids}
    for row in option_rows:
        options[row["question_id"]].append(dict(row))
    for question in questions:
        question["options"] = options[question["id"]]
    return questions


def diagnostic_question_set(questions, subjects, count):
    """Choose a deterministic round-robin sample across available subjects."""
    by_subject = {subject: [] for subject in subjects}
    for question in questions:
        if question["subject"] in by_subject:
            by_subject[question["subject"]].append(question)
    selected = []
    while len(selected) < count:
        added = False
        for subject in subjects:
            pool = by_subject[subject]
            if pool:
                selected.append(pool.pop(0))
                added = True
                if len(selected) >= count:
                    break
        if not added:
            break
    return selected
