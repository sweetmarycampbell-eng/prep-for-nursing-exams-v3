import json
import os
import shutil
import subprocess
import uuid

import bcrypt
import pytest

from db import get_db, utcnow
from exam_display import (
    answer_text, format_answer, format_datetime, format_duration, ordinal,
    ordered_review, render_distractor_notes, render_inline_text,
    render_passage_text, render_rich_text, track_label,
)
from security import sanitize_html

OPTIONS = [{"option_key": k, "text_html": t} for k, t in (("A", "Alpha"), ("B", "Beta"), ("C", "Gamma"))]
HASH = bcrypt.hashpw(b"unused-password", bcrypt.gensalt(rounds=4)).decode()


def rich(text):
    return str(render_rich_text(text))


# Renderer

def test_paragraphs_and_line_breaks():
    assert rich("One\nTwo\r\n\r\nThree") == "<p>One<br>Two</p><p>Three</p>"
    assert rich(None) == "" and rich("  \n ") == ""


def test_emphasis_leaves_math_and_footnotes_alone():
    assert rich("*note* and **bold**") == "<p><em>note</em> and <strong>bold</strong></p>"
    assert rich("2*3*4 and 5 * 6 * 7") == "<p>2*3*4 and 5 * 6 * 7</p>"
    assert rich("*Footnote without end") == "<p>*Footnote without end</p>"
    assert rich("_____ blank _____") == "<p>_____ blank _____</p>"


def test_lists():
    assert rich("Intro:\n- a\n- b") == "<p>Intro:</p><ul><li>a</li><li>b</li></ul>"
    assert rich("1. a\n2. b") == "<ol><li>a</li><li>b</li></ol>"
    assert rich("3. c\n\n4. d") == '<ol start="3"><li>c</li><li>d</li></ol>'
    assert rich("1.5 mL") == "<p>1.5 mL</p>"


@pytest.mark.parametrize("source", [
    "| Day | Visits |\n|---|:---:|\n| Mon | 42 |",
    "Day | Visits\n----|-----\nMon | 42",
    "| Day | Visits | | --- | --- | | Mon | 42 |",
    "| Day | Visits | | Mon | 42 |",
])
def test_tables(source):
    out = rich(source)
    assert 'class="rich-table-wrap"' in out
    assert "<thead><tr><th>Day</th><th>Visits</th></tr></thead>" in out
    assert "<tbody><tr><td>Mon</td><td>42</td></tr></tbody>" in out
    assert "|" not in out and "---" not in out


def test_table_between_text():
    out = rich("Caption\nA | B\n--|--\n1 | 2\n\nAfter")
    assert out.startswith("<p>Caption</p>") and out.endswith("<p>After</p>")
    flat = rich("Before | A | B | | 1 | 2 | After")
    assert flat.startswith("<p>Before</p>") and flat.endswith("<p>After</p>")


def test_pipes_in_prose_stay_text():
    for text in ("Error = |a - b| / b", "Topic | Target: 60 sec", "Strength: 5 mg | Volume: 1 mL\nRoute: PO | Lot: 9"):
        assert "<table" not in rich(text)


def test_key_value_table_only_when_called_a_table():
    assert "<th>Day</th>" in rich("The table shows visits.\n\nDay: Visits\nMon: 4\nTue: 5")
    assert "<table" not in rich("Order card\n\nDrug: Saline\nDose: 4\nRate: 5")


def test_entities_are_not_double_escaped():
    stored = sanitize_html("A & B > 10 and x < 5")
    assert "&amp;" in stored
    assert rich(stored) == "<p>A &amp; B &gt; 10 and x &lt; 5</p>"
    assert rich(sanitize_html(stored)) == rich(stored)
    assert rich("AT&T &copy") == "<p>AT&amp;T &amp;copy</p>"


@pytest.mark.parametrize("payload", [
    "<script>alert(1)</script>", "&lt;script&gt;alert(1)&lt;/script&gt;",
    "&amp;lt;img src=x onerror=alert(1)&amp;gt;", '<img src=x onerror="alert(1)">',
    '<a href="javascript:alert(1)">x</a>', "**<svg onload=alert(1)>**",
    "| <iframe src=x> | b |\n|---|---|\n| 1 | 2 |", "- <script>x</script>",
    '<strong onclick="alert(1)">x</strong>', "&#60;script&#62;",
])
def test_xss_is_escaped(payload):
    for out in (rich(payload), str(render_inline_text(payload))):
        for bad in ("<script", "<img", "<a ", "<svg", "<iframe", '<strong onclick'):
            assert bad not in out


def test_editor_formatting_tags_are_rebuilt_without_attributes():
    assert rich(sanitize_html('<strong class="x">Hi</strong> H<sub>2</sub>O')) == "<p><strong>Hi</strong> H<sub>2</sub>O</p>"
    assert rich("&lt;strong&gt;x&lt;/strong&gt;") == "<p>&lt;strong&gt;x&lt;/strong&gt;</p>"
    assert rich("<strong>open") == "<p>open</p>"
    assert "<td>1</td>" in rich("<table><tr><th>a</th><th>b</th></tr><tr><td>1</td><td>2</td></tr></table>")


def test_inline_options_keep_literal_markers():
    assert str(render_inline_text("- 5 *units*")) == "- 5 <em>units</em>"


# Answers and notes

def test_answer_formatting():
    assert str(format_answer("mcq", "B", OPTIONS)) == "<strong>B.</strong> Beta"
    sata = str(format_answer("sata", ["C", "A"], OPTIONS))
    assert sata.index("Alpha") < sata.index("Gamma") and "[" not in sata
    ordered = str(format_answer("ordered", ["C", "A", "B"], OPTIONS))
    assert ordered.startswith("<ol") and ordered.index("Gamma") < ordered.index("Alpha")
    assert str(format_answer("fill_blank", ["17"], is_correct_key=True, accepted=["17", "17.0"])) == "17"
    assert str(format_answer("fill_blank", [], is_correct_key=True, accepted=["42.0"])) == "42"
    assert str(format_answer("fill_blank", ["LOW"], is_correct_key=True, accepted=["low"])) == "low"
    assert str(format_answer("fill_blank", ["LOW"], is_correct_key=True, stem="Use lowercase.")) == "low"
    assert str(format_answer("fill_blank", "<b>x</b>")) == "&lt;b&gt;x&lt;/b&gt;"
    assert str(format_answer("mcq", None, OPTIONS)) == "No answer"
    assert str(format_answer("sata", [], OPTIONS)) == "No answer"
    hot = str(format_answer("hotspot", {"x": 10, "y": 20, "width": 5, "height": 5}, is_correct_key=True))
    assert "{" not in hot and "10%" in hot
    assert answer_text("ordered", ["B", "A"], OPTIONS) == "(1) B. Beta; (2) A. Alpha"


def test_ordered_review():
    rows = ordered_review(["A", "B", "C"], ["A", "C", "B"], OPTIONS)
    assert [row["matches"] for row in rows] == [True, False, False]
    assert ordered_review(["A", "B"], None, OPTIONS)[0]["chosen_html"] is None


def test_distractor_notes():
    out = str(render_distractor_notes(json.dumps({"C": "Too &gt; high", "B": "Too low"}), "mcq", "A"))
    assert "<strong>Why B is wrong:</strong> Too low" in out and "Too &gt; high" in out
    assert "{" not in out and out.index("Why B") < out.index("Why C")
    for empty in (None, "", "{}", "[]", '{"A": " "}'):
        assert str(render_distractor_notes(empty)) == ""
    assert "About A:" in str(render_distractor_notes('{"A": "x"}', "ordered", ["A"]))


def test_track_labels():
    assert track_label("teas7") == "TEAS 7" and track_label("hesi_a2") == "HESI A2"


def test_ordinal_suffixes_for_zero_through_125_and_teens():
    for number in range(126):
        last_two = number % 100
        suffix = "th" if 11 <= last_two <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
        assert ordinal(number) == f"{number}{suffix}"
    assert [ordinal(n) for n in (11, 12, 13, 21, 22, 23, 72, 81, 101, 111, 112, 113)] == [
        "11th", "12th", "13th", "21st", "22nd", "23rd",
        "72nd", "81st", "101st", "111th", "112th", "113th",
    ]


def test_datetime_duration_and_passage_paragraph_display():
    assert format_datetime("2026-12-31T00:20:21.985530+00:00") == "31 Dec 2026, 3:20 AM (EAT)"
    assert format_duration(None) == "—"
    assert format_duration(0) == "—"
    assert format_duration(0.25) == "<1 sec"
    assert format_duration(2) == "2 sec"
    passage = str(render_passage_text("First <script>alert(1)</script>\n\nSecond &amp; final"))
    assert passage.count('class="passage-paragraph-number"') == 2
    assert ">1</span>" in passage and ">2</span>" in passage
    assert "<script>" not in passage and "&lt;script&gt;" in passage


# Pages

def _login(app, client, track="teas7", grants=(), role="student"):
    token = uuid.uuid4().hex
    with app.app_context():
        db = get_db()
        user_id = db.execute(
            """INSERT INTO users (email,password_hash,role,primary_track,active_track_access_json,
               active_session_token,is_active,created_at) VALUES (?,?,?,?,?,?,1,?)""",
            (token + "@example.test", HASH, role, track, json.dumps(list(grants)), token, utcnow()),
        ).lastrowid
        db.commit()
    with client.session_transaction() as session:
        session.update(user_id=user_id, session_token=token, role=role)


def _question(app, kind="mcq", correct=("A",), stem="Stem", notes=None, passage=None, unscored=0, accepted=None):
    with app.app_context():
        db = get_db()
        passage_id = None
        if passage:
            passage_id = db.execute(
                "INSERT INTO passages (track,subject,title,body_html,created_at) VALUES ('teas7','Reading','T &amp; U',?,?)",
                (passage, utcnow())).lastrowid
        qid = db.execute(
            """INSERT INTO questions (track,subject,question_type,stem_html,passage_id,correct_answer_json,
               accepted_text_answers_json,rationale_concept,rationale_steps,distractor_notes_json,mnemonic,
               difficulty,is_unscored_pretest,qa_status,created_at,updated_at)
               VALUES ('teas7','Reading',?,?,?,?,?,'Concept','1. One\n2. Two',?,'Cue','easy',?,'published',?,?)""",
            (kind, stem, passage_id, json.dumps(list(correct)), json.dumps(accepted) if accepted else None,
             json.dumps(notes or {}), unscored, utcnow(), utcnow())).lastrowid
        if kind != "fill_blank":
            for index, option in enumerate(OPTIONS):
                db.execute("INSERT INTO options (question_id,option_key,text_html,is_correct,sort_order) VALUES (?,?,?,?,?)",
                           (qid, option["option_key"], option["text_html"], int(option["option_key"] in correct), index))
        db.commit()
        return qid


def _exam(app, qids=(), track="teas7", sections=1):
    with app.app_context():
        db = get_db()
        exam_id = db.execute(
            """INSERT INTO exams (track,subject,slug,title,exam_kind,duration_minutes,allow_section_backtrack,
               is_free,is_published,created_at,updated_at) VALUES (?,'Reading',?,'Exam','free_sample',30,0,1,1,?,?)""",
            (track, uuid.uuid4().hex, utcnow(), utcnow())).lastrowid
        ids = [db.execute("""INSERT INTO exam_sections (exam_id,title,subject,section_order,duration_minutes,unscored_count)
                             VALUES (?,'Part','Reading',?,10,1)""", (exam_id, n)).lastrowid for n in range(1, sections + 1)]
        for n, qid in enumerate(qids):
            db.execute("INSERT INTO exam_questions (exam_id,section_id,question_id,question_order,points) VALUES (?,?,?,?,1)",
                       (exam_id, ids[n % sections], qid, n + 1))
        db.commit()
        return exam_id


def _start(client, exam_id, mode="timed"):
    return client.post("/student/exams/{}/start".format(exam_id), data={"acknowledged": "1", "mode": mode}).headers["Location"]


def _page(client, url):
    response = client.get(url)
    assert response.status_code == 200
    return response.get_data(as_text=True)


def test_pretest_hidden_from_students(app, client):
    _login(app, client)
    exam_id = _exam(app, [_question(app), _question(app, unscored=1)])
    pages = [_page(client, "/student/exams/{}".format(exam_id))]
    url = _start(client, exam_id)
    pages.append(_page(client, url))
    client.post(url + "/submit")
    pages += [_page(client, url + "/result"), _page(client, url + "/report")]
    for page in pages:
        assert "pretest" not in page.lower() and "unscored" not in page.lower()
    assert client.get(url + "/report.pdf").status_code == 200


def test_player_markup(app, client):
    _login(app, client)
    url = _start(client, _exam(app, [_question(app, stem="| a | b |\n|---|---|\n| 1 | 2 |"),
                                     _question(app, "ordered", ("B", "A", "C"))]))
    page = _page(client, url)
    assert "data-passage-pane" not in page and "data-mobile-panel" not in page
    assert "exam-workspace--single" in page
    assert "--:--" not in page and ('aria-live="off">30:00<' in page or 'aria-live="off">29:59<' in page)
    assert "data-prev-question disabled" in page
    assert 'data-has-next-section="false"' in page and "data-finish-dialog" in page
    assert '<table class="rich-table">' in page
    assert 'data-ordered-key="A"><span class="exam-option-key">A</span>' in page
    assert "data-calculator-close" in page


def test_passage_and_sections(app, client):
    _login(app, client)
    url = _start(client, _exam(app, [_question(app, passage="One\n\n*Note*"), _question(app)], sections=2))
    page = _page(client, url)
    assert "data-passage-pane" in page and "<h2>T &amp; U</h2>" in page
    assert '<p class="passage-paragraph"><span class="passage-paragraph-number" aria-label="Paragraph 1">1</span>One</p>' in page
    assert '<p class="passage-paragraph"><span class="passage-paragraph-number" aria-label="Paragraph 2">2</span><em>Note</em></p>' in page
    assert 'data-has-next-section="true"' in page
    assert client.post(url + "/next-section", json={}).get_json()["next_url"] == url
    assert 'data-has-next-section="false"' in _page(client, url)
    assert client.post(url + "/next-section", json={}).get_json()["finished"] is True


def test_feedback_and_results(app, client):
    _login(app, client)
    mcq = _question(app, notes={"B": "Over &gt;10"})
    fill = _question(app, "fill_blank", ("LOW",), accepted={"answers": ["low"]})
    order = _question(app, "ordered", ("A", "B", "C"))
    url = _start(client, _exam(app, [mcq, fill, order]), "tutor")
    for qid, answer in ((mcq, "B"), (fill, "low"), (order, ["A", "C", "B"])):
        assert client.post(url + "/answer", json={"question_id": qid, "answer": answer}).status_code == 200
    data = client.post(url + "/check", json={"question_id": mcq}).get_json()
    assert data["correct_answer_html"] == "<strong>A.</strong> Alpha"
    assert "Why B is wrong:</strong> Over &gt;10" in data["distractor_notes"]
    assert "<ol>" in data["rationale_steps"]
    data = client.post(url + "/check", json={"question_id": fill}).get_json()
    assert data["correct_answer_html"] == "low" and data["distractor_notes"] == ""
    client.post(url + "/submit")
    page = _page(client, url + "/result")
    assert page.count("Distractor notes:") == 1
    assert page.count("Correct position") == 1 and page.count("Wrong position") == 2
    assert page.count(">Correct answer</span>") == 1
    for text in (page, _page(client, url + "/report")):
        assert "[&#39;" not in text and "&#34;B&#34;" not in text


def test_result_and_report_have_passage_groups_and_keyboard_navigator(app, client):
    _login(app, client)
    qids = [
        _question(app, passage="Passage A paragraph one.\n\nPassage A paragraph two.", stem="Question A1", notes={"B": "Wrong because it misses the main idea."}),
        _question(app, passage="Passage A paragraph one.\n\nPassage A paragraph two.", stem="Question A2"),
        _question(app, passage="Passage B paragraph one.", stem="Question B1"),
        _question(app, passage="Passage B paragraph one.", stem="Question B2"),
    ]
    with app.app_context():
        db = get_db()
        passage_a = db.execute("SELECT passage_id FROM questions WHERE id=?", (qids[0],)).fetchone()[0]
        passage_b = db.execute("SELECT passage_id FROM questions WHERE id=?", (qids[2],)).fetchone()[0]
        db.execute("UPDATE questions SET passage_id=? WHERE id=?", (passage_a, qids[1]))
        db.execute("UPDATE questions SET passage_id=? WHERE id=?", (passage_b, qids[3]))
        db.commit()
    url = _start(client, _exam(app, qids), "timed")
    attempt_id = url.split("/")[-1]
    live_page = _page(client, url)
    positions = [live_page.index(f'data-question-id="{qid}"') for qid in qids]
    assert positions == sorted(positions)
    client.post(url + "/submit")
    result = _page(client, url + "/result")
    report = _page(client, url + "/report")
    assert 'aria-label="Jump to question"' in result and 'href="#jump-q-1"' in result
    assert 'href="#portal-main">Back to top</a>' in result
    assert result.count('class="result-passage"') == 2
    assert "Passage A paragraph one." in result and "Paragraph 1" in result and "Paragraph 2" in result
    assert f'id="jump-q-1"' in result and f'id="jump-q-4"' in result
    assert report.count('class="result-passage"') == 2
    assert "Answer options" in report and "Memory cue:" in report
    assert "Why the wrong answers are wrong:" in report
    assert client.get(f"/student/attempts/{attempt_id}/report.pdf").data.startswith(b"%PDF")


def test_track_names_on_pages(app, client):
    _login(app, client)
    _exam(app, [_question(app)])
    assert '<p class="portal-kicker">TEAS 7</p>' in _page(client, "/student/practice")
    billing = _page(client, "/student/billing")
    assert '<p class="portal-kicker">HESI A2</p>' in billing and ">hesi_a2<" not in billing


def test_wrong_track_explains_but_still_denies(app, client):
    _login(app, client)
    target = "/student/exams/{}".format(_exam(app, track="hesi_a2"))
    assert 'href="{}"'.format(target) in _page(client, "/free-practice")
    response = client.get(target)
    assert response.status_code == 403 and "This exam is part of HESI A2." in response.get_data(as_text=True)
    assert client.post(target + "/start", data={"acknowledged": "1"}).status_code == 403
    _login(app, client, grants=("teas7", "hesi_a2"))
    response = client.get(target)
    assert response.status_code == 403 and "Switch to HESI A2" in response.get_data(as_text=True)


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_calculator_parser():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "js", "exam_calculator.js")
    script = """
    const c = require(process.argv[1]);
    const run = (keys) => { const k = c.createCalculator(); for (const key of keys) key === '=' ? k.equals() : k.press(key); return k.display(); };
    console.log(JSON.stringify([run('2+3×4='), run('0.1+0.2='), run('123⌫'), run('8÷2−1×3='), run('1÷0='),
      run('−3×−2='), run('2+3=+1='), run('1.1×3='), run('5+×2=')]));
    """
    out = subprocess.run(["node", "-e", script, path], capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == ["14", "0.3", "12", "1", "Error", "6", "6", "3.3", "10"]
