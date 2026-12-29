import json
import math
import re
import unicodedata


def _as_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, list) else [parsed]
        except json.JSONDecodeError:
            return [value]
    return [value]


def normalize_text(value):
    text = unicodedata.normalize("NFKC", "" if value is None else str(value))
    text = text.replace("−", "-").replace("–", "-").replace("—", "-")
    text = text.lower().strip()
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\s*°\s*", "°", text)
    text = re.sub(r"\s*([.,!?])\s*", r"\1", text)
    return text


def grade_fill_blank(answer, accepted_answers, tolerance=1e-9):
    normalized_answer = normalize_text(answer)
    for candidate in _as_list(accepted_answers):
        candidate_text = normalize_text(candidate)
        if normalized_answer == candidate_text:
            return True
        try:
            expected = float(re.sub(r"[\s,%]", "", candidate_text))
            actual = float(re.sub(r"[\s,%]", "", normalized_answer))
            if math.isclose(actual, expected, rel_tol=tolerance, abs_tol=tolerance):
                return True
        except (ValueError, TypeError):
            pass
    return False


def normalize_hotspot_point(point):
    if isinstance(point, dict):
        return {
            "x": float(point.get("x", point.get("left", 0))),
            "y": float(point.get("y", point.get("top", 0))),
        }
    if isinstance(point, (list, tuple)) and len(point) >= 2:
        return {"x": float(point[0]), "y": float(point[1])}
    raise ValueError("Invalid hotspot point")


def grade_hotspot(answer, correct_answer, tolerance=2.0):
    answer_point = normalize_hotspot_point(answer)
    correct_list = _as_list(correct_answer)
    if not correct_list:
        return False
    for rect in correct_list:
        if isinstance(rect, dict) and "points" in rect:
            points = rect["points"]
            if len(points) >= 3:
                inside = False
                px, py = answer_point["x"], answer_point["y"]
                j = len(points) - 1
                for i in range(len(points)):
                    xi, yi = normalize_hotspot_point(points[i]).values()
                    xj, yj = normalize_hotspot_point(points[j]).values()
                    if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / (yj - yi + 1e-12) + xi):
                        inside = not inside
                    j = i
                if inside:
                    return True
        if isinstance(rect, dict) and "x" in rect and "y" in rect:
            if "width" in rect or "w" in rect:
                cx = float(rect["x"])
                cy = float(rect["y"])
                width = float(rect.get("width", rect.get("w", 0)))
                height = float(rect.get("height", rect.get("h", 0)))
                if cx <= answer_point["x"] <= cx + width and cy <= answer_point["y"] <= cy + height:
                    return True
            else:
                expected = normalize_hotspot_point(rect)
                if abs(answer_point["x"] - expected["x"]) <= tolerance and abs(answer_point["y"] - expected["y"]) <= tolerance:
                    return True
        elif isinstance(rect, (list, tuple)) and len(rect) >= 4:
            cx, cy, width, height = map(float, rect[:4])
            if cx <= answer_point["x"] <= cx + width and cy <= answer_point["y"] <= cy + height:
                return True
    return False


def grade_question(question_type, selected_answer, correct_answer, accepted_answers=None,
                   points=1.0, negative_marking_ratio=0.0, tolerance=1e-9):
    ratio = max(0.0, float(negative_marking_ratio or 0.0))
    correct = False
    if question_type == "mcq":
        correct = str(selected_answer) == str(correct_answer)
    elif question_type == "sata":
        selected = set(str(v) for v in _as_list(selected_answer))
        expected = set(str(v) for v in _as_list(correct_answer))
        correct = selected == expected
    elif question_type == "fill_blank":
        correct = grade_fill_blank(selected_answer, accepted_answers or correct_answer, tolerance)
    elif question_type == "ordered":
        correct = _as_list(selected_answer) == _as_list(correct_answer)
    elif question_type == "hotspot":
        correct = grade_hotspot(selected_answer, correct_answer)
    points_earned = float(points) if correct else -float(points) * ratio
    if not correct and ratio == 0:
        points_earned = 0.0
    return {
        "is_correct": correct,
        "points_earned": points_earned,
        "negative_marking_ratio": ratio,
    }
