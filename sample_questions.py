"""Public TEAS 7 sample questions, taken from the free Practice Test 1 exams."""
import json
import os

SAMPLE_PATH_PREFIX = "/teas-7-practice-questions/"

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "sample_questions.json"), encoding="utf-8") as _source:
    SAMPLE_PAGES = json.load(_source)

_SUBJECT_ALIASES = {
    "science": "science",
    "reading": "reading",
    "math": "math",
    "mathematics": "math",
    "english": "english",
    "english & language usage": "english",
    "english and language usage": "english",
}


def sample_slug_for_subject(subject):
    return _SUBJECT_ALIASES.get((subject or "").strip().lower())
