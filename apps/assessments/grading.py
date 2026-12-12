"""Pure grading logic (no I/O). Types: single, multiple, true_false, fill_blank, short, long, matching, ordering, coding.
Objective types grade all-or-nothing (no partial credit); long and coding are always graded by a human; short is
auto-graded only when the question defines accepted answers."""
import random
from decimal import Decimal

OBJECTIVE_OPTION_TYPES = ("single", "multiple", "true_false")
MANUAL_TYPES = ("long", "coding")


def norm_text(s, case_sensitive=False) -> str:
    s = " ".join(str(s or "").split())
    return s if case_sensitive else s.casefold()


def is_manual(qtype: str, config: dict) -> bool:
    if qtype in MANUAL_TYPES:
        return True
    if qtype == "short":
        return not (config or {}).get("accepted")
    return False


def build_snapshot(question, *, shuffle_options=False, rng=None):
    """Returns (snapshot, answer_key). The snapshot is what the learner sees; the key never leaves the server before release."""
    rng = rng or random.SystemRandom()
    opts = list(question.options.all())
    snap = {"text": question.text, "type": question.type, "hint": question.hint, "image": bool(question.image), "audio": bool(question.audio)}
    key: dict = {}
    t = question.type
    if t in OBJECTIVE_OPTION_TYPES:
        if shuffle_options and t != "true_false":
            rng.shuffle(opts)
        snap["options"] = [{"id": o.pk, "text": o.text} for o in opts]
        key = {"correct_ids": sorted(o.pk for o in opts if o.is_correct)}
    elif t == "ordering":
        correct = [o.pk for o in sorted(opts, key=lambda o: (o.position, o.pk))]
        shown = opts[:]
        for _ in range(5):  # never serve the items already in the correct order
            rng.shuffle(shown)
            if len(shown) < 2 or [o.pk for o in shown] != correct:
                break
        snap["options"] = [{"id": o.pk, "text": o.text} for o in shown]
        key = {"order": correct}
    elif t == "matching":
        right = [o.match_text for o in opts]
        rng.shuffle(right)
        snap["left"] = [{"id": o.pk, "text": o.text} for o in opts]
        snap["right"] = right
        key = {"pairs": {str(o.pk): o.match_text for o in opts}}
    elif t == "fill_blank":
        answers = (question.config or {}).get("answers", [])
        snap["blanks"] = len(answers)
        key = {"answers": answers, "case_sensitive": bool((question.config or {}).get("case_sensitive", False))}
    elif t == "short":
        cfg = question.config or {}
        key = {"accepted": cfg.get("accepted", []), "case_sensitive": bool(cfg.get("case_sensitive", False))}
        snap["max_length"] = int(cfg.get("max_length", 500))
    elif t == "long":
        snap["max_length"] = int((question.config or {}).get("max_length", 5000))
    elif t == "coding":
        snap["language"] = (question.config or {}).get("language", "")
        snap["max_length"] = int((question.config or {}).get("max_length", 10000))
    return snap, key


def validate_answer_shape(qtype: str, snapshot: dict, answer):
    """Raises ValueError with a learner-safe message when the payload cannot be an answer to this question. None = clear the answer."""
    if answer is None:
        return None
    ids = {o["id"] for o in snapshot.get("options", [])} | {o["id"] for o in snapshot.get("left", [])}
    if qtype in ("single", "true_false"):
        if not isinstance(answer, int) or isinstance(answer, bool) or answer not in ids:
            raise ValueError("Choose one of the listed options.")
        return answer
    if qtype in ("multiple", "ordering"):
        if not isinstance(answer, list) or len(set(answer)) != len(answer) or any((not isinstance(a, int) or isinstance(a, bool) or a not in ids) for a in answer):
            raise ValueError("Provide a list of option ids from this question, without repeats.")
        if qtype == "ordering" and len(answer) != len(ids):
            raise ValueError("Order every item.")
        return answer
    if qtype == "matching":
        if not isinstance(answer, dict) or any(str(k) not in {str(i) for i in ids} or not isinstance(v, str) or v not in snapshot.get("right", []) for k, v in answer.items()):
            raise ValueError("Match items using the listed choices.")
        return {str(k): v for k, v in answer.items()}
    if qtype == "fill_blank":
        if not isinstance(answer, list) or len(answer) != snapshot.get("blanks", 0) or any(not isinstance(a, str) or len(a) > 300 for a in answer):
            raise ValueError("Fill every blank with short text.")
        return answer
    if qtype in ("short", "long", "coding"):
        if not isinstance(answer, str) or len(answer) > snapshot.get("max_length", 5000):
            raise ValueError("Answer is too long or not text.")
        return answer
    raise ValueError("Unsupported question type.")


def grade(qtype: str, key: dict, answer, marks: Decimal, negative: Decimal):
    """Returns (is_correct | None, marks_awarded | None). (None, None) means 'needs a human'. Unanswered = (False, 0) with no penalty."""
    if qtype in MANUAL_TYPES or (qtype == "short" and not key.get("accepted")):
        return (None, None) if answer not in (None, "", []) else (False, Decimal("0"))
    if answer in (None, "", [], {}):
        return False, Decimal("0")
    if qtype in ("single", "true_false"):
        ok = [answer] == key.get("correct_ids")
    elif qtype == "multiple":
        ok = sorted(answer) == key.get("correct_ids")
    elif qtype == "ordering":
        ok = answer == key.get("order")
    elif qtype == "matching":
        ok = answer == key.get("pairs")
    elif qtype == "fill_blank":
        cs = key.get("case_sensitive", False)
        accepted = key.get("answers", [])
        ok = len(accepted) == len(answer) and all(norm_text(a, cs) in {norm_text(x, cs) for x in (acc if isinstance(acc, list) else [acc])} for a, acc in zip(answer, accepted))
    elif qtype == "short":
        cs = key.get("case_sensitive", False)
        ok = norm_text(answer, cs) in {norm_text(x, cs) for x in key["accepted"]}
    else:
        return None, None
    return (True, Decimal(marks)) if ok else (False, -Decimal(negative))
