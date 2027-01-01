"""Safe display helpers for student-facing exam content.

Stored content has passed through sanitize_html(), so characters such as
&, < and > are saved as entities. Everything here decodes those entities,
escapes the text exactly once, and only then adds its own markup.
"""
import html
import json
import re
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from markupsafe import Markup

TRACK_LABELS = {"teas7": "TEAS 7", "hesi_a2": "HESI A2", "bundle": "TEAS 7 + HESI A2"}

_ENTITY = re.compile(r"&(?:#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,31});")

# Formatting tags written by the admin editor toolbar. They are swapped for
# private placeholders before decoding, so no stored markup or attribute is
# ever copied into the output.
_INLINE_TAGS = ("strong", "em", "u", "s", "sub", "sup", "code")
_PLACEHOLDERS = {}
for _index, _tag in enumerate(_INLINE_TAGS):
    _PLACEHOLDERS["<" + _tag + ">"] = chr(0xE000 + _index * 2)
    _PLACEHOLDERS["</" + _tag + ">"] = chr(0xE001 + _index * 2)
_RESTORE = {value: key for key, value in _PLACEHOLDERS.items()}
_SENTINELS = re.compile("[\ue000-\ue0ff]")
_LEGACY_TAG = re.compile(r"<(/?)(p|br|strong|em|u|s|sub|sup|ul|ol|li|blockquote|code|pre|span|table|thead|tbody|tr|th|td)((?:\s+[a-z]+=\"[^\"]*\")*)\s*/?>", re.I)
_LEGACY_TABLE = re.compile(r"<table(?:\s[^>]*)?>(.*?)</table>", re.I | re.S)
_LEGACY_ROW = re.compile(r"<tr(?:\s[^>]*)?>(.*?)</tr>", re.I | re.S)
_LEGACY_CELL = re.compile(r"<t([hd])(?:\s[^>]*)?>(.*?)</t[hd]>", re.I | re.S)
_LEGACY_OL = re.compile(r"<ol(?:\s[^>]*)?>(.*?)</ol>", re.I | re.S)

_BOLD_ITALIC = re.compile(r"(?<![\w*])\*\*\*(?=[^\s*])(.+?)(?<=[^\s*])\*\*\*(?![\w*])")
_BOLD = re.compile(r"(?<![\w*])\*\*(?=[^\s*])(.+?)(?<=[^\s*])\*\*(?![\w*])")
_ITALIC = re.compile(r"(?<![\w*])\*(?=[^\s*])([^*]+?)(?<=[^\s*])\*(?![\w*])")

_BULLET = re.compile(r"^[-*\u2022]\s+(\S.*)$")
_NUMBERED = re.compile(r"^(\d{1,3})\.\s+(\S.*)$")
_SEPARATOR_CELL = re.compile(r"^:?-{2,}:?$")
_KEY_VALUE = re.compile(r"^([^:|]{1,60}):\s+([^:|]{1,60})$")
_NUMERIC_START = re.compile(r"^[$\u2212+-]?\d")


def _escape(text):
    return html.escape(text, quote=True)


def _unescape_once(text):
    return _ENTITY.sub(lambda match: _SENTINELS.sub("", html.unescape(match.group(0))), text)


def decode_entities(text):
    """Decode stored entities, including ones re-encoded by repeated saves."""
    text = "" if text is None else str(text)
    for _ in range(4):
        decoded = _unescape_once(text)
        if decoded == text:
            break
        text = decoded
    return text


def _legacy_to_text(source):
    if "<" not in source:
        return source

    def table(match):
        rows = []
        for row in _LEGACY_ROW.findall(match.group(1)):
            cells = [" ".join(cell.split()).replace("|", "/") for _, cell in _LEGACY_CELL.findall(row)]
            if cells:
                rows.append(cells)
        if not rows:
            return match.group(1)
        width = max(len(row) for row in rows)
        lines = ["| " + " | ".join(row + [""] * (width - len(row))) + " |" for row in rows]
        lines.insert(1, "| " + " | ".join(["---"] * width) + " |")
        return "\n\n" + "\n".join(lines) + "\n\n"

    def ordered(match):
        counter = [0]

        def item(_):
            counter[0] += 1
            return "\n{}. ".format(counter[0])
        return "\n\n" + re.sub(r"<li(?:\s[^>]*)?>", item, match.group(1), flags=re.I) + "\n\n"

    source = _LEGACY_TABLE.sub(table, source)
    source = _LEGACY_OL.sub(ordered, source)

    def tag(match):
        closing, name = match.group(1), match.group(2).lower()
        if name in _INLINE_TAGS:
            return _PLACEHOLDERS["<" + closing + name + ">"]
        if name == "br":
            return "\n"
        if name in ("p", "ul", "blockquote", "pre"):
            return "\n\n"
        if name == "li":
            return "" if closing else "\n- "
        return ""
    return _LEGACY_TAG.sub(tag, source)


def _prepare(value):
    source = "" if value is None else str(value)
    source = _SENTINELS.sub("", source).replace("\r\n", "\n").replace("\r", "\n")
    source = decode_entities(_legacy_to_text(source))
    return _escape(source).strip()


def _restore_tags(text):
    if not _SENTINELS.search(text):
        return text
    # Only balanced, properly nested pairs survive.
    out, stack = [], []
    for char in text:
        tag = _RESTORE.get(char)
        if tag is None:
            out.append(char)
        elif not tag.startswith("</"):
            stack.append((tag[1:-1], len(out)))
            out.append("")
        elif stack and stack[-1][0] == tag[2:-1]:
            name, position = stack.pop()
            out[position] = "<" + name + ">"
            out.append(tag)
    return "".join(out)


def _inline(text):
    """Format one already-escaped line."""
    text = _restore_tags(text)
    if "*" in text and "<" in text:
        return "".join(part if part.startswith("<") else _emphasis(part) for part in re.split(r"(</?[a-z]+>)", text))
    return _emphasis(text)


def _emphasis(text):
    if "*" in text:
        text = _BOLD_ITALIC.sub(r"<strong><em>\1</em></strong>", text)
        text = _BOLD.sub(r"<strong>\1</strong>", text)
        text = _ITALIC.sub(r"<em>\1</em>", text)
    return text


def _cells(line):
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [cell.strip() for cell in line.split("|")]


def _is_separator(line):
    if "|" not in line:
        return False
    cells = _cells(line)
    return len(cells) >= 2 and all(_SEPARATOR_CELL.match(cell) for cell in cells)


def _is_fenced(line):
    line = line.strip()
    return len(line) > 2 and line.startswith("|") and line.endswith("|") and line.count("|") >= 3


def _table(header, rows):
    width = max([len(header)] + [len(row) for row in rows])

    def cells(row, tag):
        row = row + [""] * (width - len(row))
        return "<tr>" + "".join("<{0}>{1}</{0}>".format(tag, _inline(cell)) for cell in row) + "</tr>"
    return ('<div class="rich-table-wrap" role="region" aria-label="Table" tabindex="0">'
            '<table class="rich-table"><thead>' + cells(header, "th") + "</thead><tbody>"
            + "".join(cells(row, "td") for row in rows) + "</tbody></table></div>")


def _split_flat_table(line):
    """Recover rows of a pipe table whose newlines were collapsed into spaces."""
    if line.count("|") < 6 or not re.search(r"\|\s+\|", line):
        return [line]
    start = line.index("|")
    tokens = [token.strip() for token in line[start:].split("|")]
    # tokens[0] is empty (text before the first pipe); each row is N cells + "".
    width = None
    for index in range(1, len(tokens)):
        if tokens[index] == "":
            width = index - 1
            break
    if not width or width < 2:
        return [line]
    rows, position = [], 1
    while position + width < len(tokens):
        row = tokens[position:position + width]
        if any(cell == "" for cell in row):
            break
        rows.append(row)
        position += width
        if position < len(tokens) - 1 and tokens[position] == "":
            position += 1
        else:
            break
    if len(rows) < 2:
        return [line]
    before = line[:start].strip()
    after = "|".join(tokens[position:]).strip()
    out = [before, ""] if before else []
    out += ["| " + " | ".join(row) + " |" for row in rows]
    if after:
        out += ["", after]
    return out


def _key_value_table(block):
    if len(block) < 3:
        return None
    pairs = []
    for line in block:
        match = _KEY_VALUE.match(line)
        if not match:
            return None
        pairs.append([match.group(1).strip(), match.group(2).strip()])
    if _NUMERIC_START.match(pairs[0][1]) or not all(_NUMERIC_START.match(value) for _, value in pairs[1:]):
        return None
    return _table(pairs[0], pairs[1:])


def render_rich_text(value):
    """Render stored exam text as safe block HTML."""
    text = _prepare(value)
    if not text:
        return Markup("")
    lines = []
    for raw in text.split("\n"):
        lines.extend(_split_flat_table(raw.strip()))
    mentions_table = bool(re.search(r"\btable\b", text, re.I))
    out, paragraph = [], []

    def flush():
        if paragraph:
            table = _key_value_table(paragraph) if mentions_table else None
            out.append(table or "<p>" + "<br>".join(_inline(line) for line in paragraph) + "</p>")
            del paragraph[:]

    index, total = 0, len(lines)
    while index < total:
        line = lines[index]
        following = lines[index + 1] if index + 1 < total else ""
        if not line:
            flush()
            index += 1
            continue

        if "|" in line and _is_separator(following) and len(_cells(line)) == len(_cells(following)):
            flush()
            header, rows = _cells(line), []
            index += 2
            while index < total and "|" in lines[index]:
                row = _cells(lines[index])
                if len(row) != len(header) and not _is_fenced(lines[index]):
                    break
                rows.append(row)
                index += 1
            out.append(_table(header, rows))
            continue
        if _is_fenced(line) and _is_fenced(following) and len(_cells(line)) == len(_cells(following)):
            flush()
            header, rows = _cells(line), []
            index += 1
            while index < total and _is_fenced(lines[index]) and len(_cells(lines[index])) == len(header):
                rows.append(_cells(lines[index]))
                index += 1
            out.append(_table(header, rows))
            continue

        if _BULLET.match(line):
            flush()
            items = []
            while index < total and _BULLET.match(lines[index]):
                items.append("<li>" + _inline(_BULLET.match(lines[index]).group(1)) + "</li>")
                index += 1
            out.append("<ul>" + "".join(items) + "</ul>")
            continue

        numbered = _NUMBERED.match(line)
        if numbered:
            flush()
            first = expected = int(numbered.group(1))
            items = []
            while index < total:
                match = _NUMBERED.match(lines[index])
                if not match or int(match.group(1)) != expected:
                    break
                items.append("<li>" + _inline(match.group(2)) + "</li>")
                expected += 1
                index += 1
                # Keep one list when items are separated by a blank line.
                if index + 1 < total and not lines[index]:
                    peek = _NUMBERED.match(lines[index + 1])
                    if peek and int(peek.group(1)) == expected:
                        index += 1
            start = ' start="{}"'.format(first) if first != 1 else ""
            out.append("<ol" + start + ">" + "".join(items) + "</ol>")
            continue

        paragraph.append(line)
        index += 1
    flush()
    return Markup("".join(out))


def render_passage_text(value):
    """Render a passage with visible paragraph numbering, using trusted output only."""
    rendered = str(render_rich_text(value))
    counter = [0]

    def number_paragraph(match):
        counter[0] += 1
        return (
            '<p class="passage-paragraph"><span class="passage-paragraph-number" '
            'aria-label="Paragraph {}">{}</span>'.format(counter[0], counter[0])
        )

    return Markup(re.sub(r"<p(?:\s[^>]*)?>", number_paragraph, rendered))


def group_questions_by_passage(questions):
    groups = []
    passage_groups = {}
    for question in questions:
        passage_id = question.get("passage_id")
        if passage_id is None:
            groups.append({
                "key": ("question", question["id"]),
                "passage_id": None,
                "passage_title": None,
                "passage_body": None,
                "passage_image_url": None,
                "passage_image_alt": None,
                "passage_image_caption": None,
                "questions": [question],
            })
            continue

        group = passage_groups.get(passage_id)
        if group is None:
            group = {
                "key": ("passage", passage_id),
                "passage_id": passage_id,
                "passage_title": question.get("passage_title"),
                "passage_body": question.get("passage_body"),
                "passage_image_url": question.get("passage_image_url"),
                "passage_image_alt": question.get("passage_image_alt"),
                "passage_image_caption": question.get("passage_image_caption"),
                "questions": [],
            }
            passage_groups[passage_id] = group
            groups.append(group)
        group["questions"].append(question)
    return groups


def render_inline_text(value):
    """Render short text such as an answer choice without block elements."""
    text = _prepare(value)
    return Markup("<br>".join(_inline(line.strip()) for line in text.split("\n") if line.strip()))


def plain_text(value):
    """Stored text as plain text, for attributes and PDF output."""
    source = _SENTINELS.sub("", "" if value is None else str(value))
    return _SENTINELS.sub("", decode_entities(_legacy_to_text(source))).strip()


def track_label(track):
    if not track:
        return ""
    return TRACK_LABELS.get(str(track), str(track).replace("_", " ").upper())


def ordinal(value):
    """Return an English ordinal for an integer."""
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return ""
    last_two = number % 100
    suffix = "th" if 11 <= last_two <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{suffix}"


def format_datetime(value, display_timezone="Africa/Nairobi"):
    """Format ISO dates/timestamps in the configured display timezone."""
    if not value:
        return "—"
    if isinstance(value, date) and not isinstance(value, datetime):
        return value.strftime("%d %b %Y")
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return str(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    try:
        parsed = parsed.astimezone(ZoneInfo(display_timezone))
    except (ZoneInfoNotFoundError, TypeError):
        parsed = parsed.astimezone(timezone.utc)
    hour = parsed.strftime("%I").lstrip("0") or "12"
    return f"{parsed.strftime('%d %b %Y')}, {hour}:{parsed.strftime('%M %p')} ({parsed.strftime('%Z')})"


def format_duration(value):
    if value is None:
        return "—"
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return "—"
    if seconds <= 0:
        return "—"
    if seconds < 1:
        return "<1 sec"
    if seconds.is_integer():
        return f"{int(seconds)} sec"
    return f"{seconds:.1f} sec"


def _load(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _as_list(value):
    if value is None or value == "":
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _number_text(value):
    text = str(value).strip()
    return re.sub(r"^(-?\d+)\.0+$", r"\1", text)


def _same_value(left, right):
    if left.casefold() == right.casefold():
        return True
    try:
        return float(left) == float(right)
    except ValueError:
        return False


def accepted_display_values(correct, accepted=None, stem=""):
    values = []
    for candidate in _as_list(accepted):
        text = _number_text(candidate)
        if text and not any(_same_value(text, seen) for seen in values):
            values.append(text)
    if values:
        return values
    # The importer upper-cases correct_answer; grading ignores case.
    wants_lower = "lowercase" in str(stem or "").lower() or "lower case" in str(stem or "").lower()
    for candidate in _as_list(correct):
        text = _number_text(candidate)
        if wants_lower and text.isupper():
            text = text.lower()
        if text:
            values.append(text)
    return values


def _coordinate(value):
    try:
        return "{:g}".format(round(float(value), 1))
    except (TypeError, ValueError):
        return "?"


def _hotspot_text(value):
    if isinstance(value, (list, tuple)) and len(value) >= 4 and not isinstance(value[0], (dict, list)):
        value = dict(zip(("x", "y", "width", "height"), value))
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        value = {"x": value[0], "y": value[1]}
    if not isinstance(value, dict):
        return "A marked area on the diagram"
    if "points" in value:
        return "A marked area on the diagram"
    x, y = _coordinate(value.get("x", value.get("left"))), _coordinate(value.get("y", value.get("top")))
    width, height = value.get("width", value.get("w")), value.get("height", value.get("h"))
    if width is not None:
        return "Area {}% wide and {}% tall, starting {}% from the left and {}% from the top of the diagram".format(
            _coordinate(width), _coordinate(height), x, y)
    return "Point {}% from the left and {}% from the top of the diagram".format(x, y)


def _option_map(options):
    return {str(option["option_key"]): option["text_html"] for option in options or []}


def _choice_html(key, choices):
    label = "<strong>" + _escape(str(key)) + ".</strong>"
    if str(key) in choices:
        return label + " " + str(render_inline_text(choices[str(key)]))
    return "<strong>" + _escape(str(key)) + "</strong>"


def _choice_text(key, choices):
    return "{}. {}".format(key, plain_text(choices[str(key)])) if str(key) in choices else str(key)


def _answer_parts(question_type, value, is_correct_key=False, accepted=None, stem=""):
    if question_type == "fill_blank" and is_correct_key:
        return accepted_display_values(value, accepted, stem)
    if question_type == "hotspot":
        if value in (None, "", [], {}):
            return []
        regions = value if isinstance(value, list) and value and isinstance(value[0], (dict, list)) else [value]
        return [_hotspot_text(region) for region in regions]
    parts = [part for part in _as_list(value) if str(part).strip()]
    if question_type == "sata":
        parts = sorted(str(part) for part in parts)
    return parts


def format_answer(question_type, value, options=None, is_correct_key=False, accepted=None, stem=""):
    """Readable, escaped HTML for a stored answer."""
    parts = _answer_parts(question_type, value, is_correct_key, accepted, stem)
    if not parts:
        return Markup("Not available" if is_correct_key else "No answer")
    choices = _option_map(options)
    if question_type == "mcq":
        return Markup(_choice_html(parts[0], choices))
    if question_type in ("sata", "ordered"):
        tag = "ol" if question_type == "ordered" else "ul"
        items = "".join("<li>" + _choice_html(part, choices) + "</li>" for part in parts)
        return Markup('<{0} class="answer-list answer-list--{1}">{2}</{0}>'.format(tag, question_type, items))
    if question_type == "fill_blank":
        return Markup(" or ".join(_escape(_number_text(part)) for part in parts))
    return Markup("; ".join(_escape(str(part)) for part in parts))


def answer_text(question_type, value, options=None, is_correct_key=False, accepted=None, stem=""):
    """Plain-text version of format_answer, for the PDF report."""
    parts = _answer_parts(question_type, value, is_correct_key, accepted, stem)
    if not parts:
        return "Not available" if is_correct_key else "No answer"
    choices = _option_map(options)
    if question_type == "mcq":
        return _choice_text(parts[0], choices)
    if question_type == "sata":
        return "; ".join(_choice_text(part, choices) for part in parts)
    if question_type == "ordered":
        return "; ".join("({}) {}".format(n, _choice_text(part, choices)) for n, part in enumerate(parts, 1))
    if question_type == "fill_blank":
        return " or ".join(_number_text(part) for part in parts)
    return "; ".join(str(part) for part in parts)


def ordered_review(correct, selected, options):
    """One row per position, comparing the student's order with the key."""
    choices = _option_map(options)
    correct = [str(key) for key in _as_list(correct)]
    selected = [str(key) for key in _as_list(selected)]
    rows = []
    for index, key in enumerate(correct):
        chosen = selected[index] if index < len(selected) else None
        rows.append({
            "position": index + 1,
            "correct_html": Markup(_choice_html(key, choices)),
            "chosen_html": Markup(_choice_html(chosen, choices)) if chosen is not None else None,
            "matches": chosen == key,
        })
    return rows


def render_distractor_notes(value, question_type=None, correct=None):
    notes = _load(value)
    if not notes:
        return Markup("")
    if isinstance(notes, str):
        return render_rich_text(notes)
    if isinstance(notes, list):
        return render_rich_text("\n\n".join(str(note) for note in notes if note))
    if not isinstance(notes, dict):
        return Markup("")
    correct_keys = {str(key) for key in _as_list(correct)} if question_type in ("mcq", "sata") else set()
    items = []
    for key in sorted(notes, key=str):
        note = notes[key]
        if note is None or not str(note).strip():
            continue
        body = str(render_rich_text(note))
        if not body:
            continue
        key = str(key).strip()
        if not re.fullmatch(r"[A-Za-z]", key):
            label = "Note:" if key.lower() in ("", "general") else key + ":"
        elif question_type == "ordered" or key in correct_keys:
            label = "About {}:".format(key)
        else:
            label = "Why {} is wrong:".format(key)
        heading = "<strong>" + _escape(label) + "</strong>"
        if body.startswith("<p>"):
            body = "<p>" + heading + " " + body[3:]
        else:
            body = "<p>" + heading + "</p>" + body
        items.append("<li>" + body + "</li>")
    return Markup('<ul class="distractor-notes">' + "".join(items) + "</ul>") if items else Markup("")


def register_filters(app):
    app.jinja_env.filters["rich_text"] = render_rich_text
    app.jinja_env.filters["passage_text"] = render_passage_text
    app.jinja_env.filters["inline_text"] = render_inline_text
    app.jinja_env.filters["plain_text"] = plain_text
    app.jinja_env.filters["track_label"] = track_label
    app.jinja_env.filters["ordinal"] = ordinal
    app.jinja_env.filters["datetime_display"] = lambda value: format_datetime(
        value, app.config.get("DISPLAY_TIME_ZONE", "Africa/Nairobi")
    )
    app.jinja_env.filters["duration_display"] = format_duration
