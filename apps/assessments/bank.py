"""Question bank: per-type validation, atomic save with options, CSV/XLSX import (validated row by row) and export."""
import csv
import io
import os
from decimal import Decimal, InvalidOperation

from django.db import transaction

from apps.common.exceptions import ServiceError
from apps.common.sanitize import clean_html, clean_text

from .models import Question, QuestionOption

MAX_OPTIONS = 10
MAX_IMPORT_ROWS = 1000
MAX_IMPORT_BYTES = 5 * 1024 * 1024
TYPES = {t for t, _ in Question.Type.choices}
OPTION_COLS = [f"option_{i}" for i in range(1, MAX_OPTIONS + 1)]
TEMPLATE_HEADER = ["type", "text", *OPTION_COLS, "correct", "marks", "negative_marks", "difficulty", "topic", "tags", "explanation", "hint"]


CONFIG_KEYS = {"answers", "accepted", "case_sensitive", "max_length", "language", "answer"}
OPTION_TYPES = ("single", "multiple", "true_false", "ordering", "matching")


def validate_payload(data: dict) -> dict:
    """Returns a cleaned copy or raises ValueError(list_of_messages). `data` has type, options[{text,is_correct,match_text}], config."""
    errs = []
    t = data.get("type")
    raw_opts = data.get("options") or []
    cfg = dict(data.get("config") or {})
    if t not in TYPES:
        raise ValueError(["Unknown question type."])
    if not isinstance(raw_opts, list) or any(not isinstance(o, dict) for o in raw_opts):
        raise ValueError(["options must be a list of objects."])
    opts = [{**o, "text": clean_text(str(o.get("text") or "")), "match_text": clean_text(str(o.get("match_text") or ""))} for o in raw_opts] if t in OPTION_TYPES else []
    cfg = {k: v for k, v in cfg.items() if k in CONFIG_KEYS}
    if len(opts) > MAX_OPTIONS:
        errs.append(f"At most {MAX_OPTIONS} options.")
    if not clean_html(str(data.get("text") or "")).strip():
        errs.append("Question text is required.")
    marks, neg = data.get("marks", Decimal("1")), data.get("negative_marks", Decimal("0"))
    if Decimal(str(neg)) > Decimal(str(marks)):
        errs.append("Negative marks cannot exceed the question's marks.")
    if t == "true_false" and not opts:
        answer = bool(cfg.pop("answer", True))
        opts = [{"text": "True", "is_correct": answer}, {"text": "False", "is_correct": not answer}]
    for o in opts:
        if not (o.get("text") or "").strip():
            errs.append("Option text cannot be empty.")
            break
    correct = [o for o in opts if o.get("is_correct")]
    if t in ("single", "true_false"):
        if len(opts) < 2:
            errs.append("Provide at least two options.")
        if len(correct) != 1:
            errs.append("Mark exactly one option as correct.")
        if t == "true_false" and len(opts) != 2:
            errs.append("True/false questions have exactly two options.")
    elif t == "multiple":
        if len(opts) < 2:
            errs.append("Provide at least two options.")
        if not correct:
            errs.append("Mark at least one correct option.")
    elif t == "ordering":
        if len(opts) < 2:
            errs.append("Provide at least two items (in the correct order).")
    elif t == "matching":
        if len(opts) < 2 or any(not (o.get("match_text") or "").strip() for o in opts):
            errs.append("Provide at least two pairs, each with both sides.")
        elif len({(o["match_text"] or "").strip() for o in opts}) != len(opts):
            errs.append("Right-hand sides must be unique.")
    elif t == "fill_blank":
        ans = cfg.get("answers")
        if not isinstance(ans, list) or not ans or any(not (isinstance(a, str) and a.strip() or isinstance(a, list) and a and all(isinstance(x, str) and x.strip() for x in a)) for a in ans):
            errs.append("config.answers must list the accepted answer(s) for each blank.")
    elif t == "short":
        acc = cfg.get("accepted", [])
        if not isinstance(acc, list) or any(not isinstance(x, str) or not x.strip() for x in acc):
            errs.append("config.accepted must be a list of strings (leave empty for manual grading).")
    if t == "short" and cfg.get("accepted") is None:
        cfg["accepted"] = []
    if t in ("long", "coding", "short", "fill_blank"):
        try:
            cfg["max_length"] = max(1, min(int(cfg["max_length"]), 20000)) if "max_length" in cfg else None
        except (TypeError, ValueError):
            errs.append("config.max_length must be a number.")
        if cfg.get("max_length") is None:
            cfg.pop("max_length", None)
    if errs:
        raise ValueError(errs)
    return {**data, "options": opts, "config": cfg}


@transaction.atomic
def save_question(owner, data: dict, instance: Question | None = None) -> Question:
    try:
        d = validate_payload(data)
    except ValueError as e:
        raise ServiceError("Invalid question.", "invalid_question", 400, {"errors": e.args[0]})
    fields = {k: d[k] for k in ("course", "topic", "difficulty", "type", "marks", "negative_marks", "hint", "tags", "config", "is_active") if k in d}
    fields["text"] = clean_html(d["text"])
    if "explanation" in d:
        fields["explanation"] = clean_html(d["explanation"])
    if "topic" in fields:
        fields["topic"] = clean_text(fields["topic"])
    if "hint" in fields:
        fields["hint"] = clean_text(fields["hint"])
    if "tags" in fields:
        fields["tags"] = [clean_text(str(t))[:50] for t in (fields["tags"] or [])][:20]
    if instance is None:
        q = Question.objects.create(owner=owner, **fields)
    else:
        for k, v in fields.items():
            setattr(instance, k, v)
        instance.save()
        q = instance
        q.options.all().delete()
    QuestionOption.objects.bulk_create([QuestionOption(question=q, text=o["text"][:500], is_correct=bool(o.get("is_correct")), position=i,
                                                       match_text=(o.get("match_text") or "")[:500]) for i, o in enumerate(d["options"])])
    return q


# ------------------------------------------------------------------ export
def export_rows(qs):
    header = TEMPLATE_HEADER
    rows = []
    for q in qs.prefetch_related("options"):
        opts = list(q.options.all())
        if q.type == "matching":
            texts = [f"{o.text}|{o.match_text}" for o in opts]
        else:
            texts = [o.text for o in opts]
        texts += [""] * (MAX_OPTIONS - len(texts))
        if q.type in ("single", "multiple", "true_false"):
            correct = ",".join(str(i + 1) for i, o in enumerate(opts) if o.is_correct)
        elif q.type == "fill_blank":
            correct = ";".join("|".join(a) if isinstance(a, list) else a for a in (q.config or {}).get("answers", []))
        elif q.type == "short":
            correct = "|".join((q.config or {}).get("accepted", []))
        else:
            correct = ""
        rows.append([q.type, q.text, *texts[:MAX_OPTIONS], correct, str(q.marks), str(q.negative_marks), q.difficulty, q.topic, ",".join(q.tags or []), q.explanation, q.hint])
    return header, rows


# ------------------------------------------------------------------ import
def _read_table(f) -> list[dict]:
    name = (getattr(f, "name", "") or "").lower()
    ext = os.path.splitext(name)[1]
    if f.size > MAX_IMPORT_BYTES:
        raise ServiceError("Import file is too large (5 MB limit).", "file_too_large", 400)
    raw = f.read()
    if ext == ".csv":
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ServiceError("CSV must be UTF-8 encoded.", "invalid_file", 400)
        try:
            reader = csv.DictReader(io.StringIO(text))
            reader.fieldnames = [(h or "").strip().lower() for h in (reader.fieldnames or [])]
            rows = []
            for r in reader:
                rows.append(r)
                if len(rows) > MAX_IMPORT_ROWS:
                    break
        except csv.Error:
            raise ServiceError("The CSV file is malformed.", "invalid_file", 400)
    elif ext == ".xlsx":
        import openpyxl

        try:
            wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        except Exception:
            raise ServiceError("The spreadsheet could not be read.", "invalid_file", 400)
        ws = wb.active
        if ws is None:
            raise ServiceError("The spreadsheet has no sheet.", "invalid_file", 400)
        it = ws.iter_rows(values_only=True)
        header = [str(h or "").strip().lower() for h in next(it, [])]

        def cell(v):
            if v is None:
                return ""
            return str(int(v)) if isinstance(v, float) and v.is_integer() else str(v)

        rows = []
        for r in it:
            if any(v not in (None, "") for v in r):
                rows.append({header[i]: cell(v) for i, v in enumerate(r) if i < len(header)})
            if len(rows) > MAX_IMPORT_ROWS:
                break
    else:
        raise ServiceError("Upload a .csv or .xlsx file.", "invalid_file_type", 400)
    if len(rows) > MAX_IMPORT_ROWS:
        raise ServiceError(f"At most {MAX_IMPORT_ROWS} rows per import.", "too_many_rows", 400)
    return rows


def _row_to_payload(row: dict) -> dict:
    g = lambda k: (row.get(k) or "").strip()
    t = g("type").lower()
    texts = [g(c) for c in OPTION_COLS if g(c)]
    correct = g("correct")
    data = {"type": t, "text": g("text"), "difficulty": (g("difficulty") or "medium").lower(), "topic": g("topic"), "explanation": g("explanation"), "hint": g("hint"),
            "tags": [x.strip() for x in g("tags").split(",") if x.strip()]}
    for key in ("marks", "negative_marks"):
        try:
            data[key] = Decimal(g(key) or ("1" if key == "marks" else "0"))
            if not data[key].is_finite() or data[key] >= Decimal("10000"):
                raise InvalidOperation
        except InvalidOperation:
            raise ValueError([f"{key} must be a number below 10000."])
        if (key == "marks" and data[key] <= 0) or (key == "negative_marks" and data[key] < 0):
            raise ValueError([f"{key} is out of range."])
    if data["difficulty"] not in ("easy", "medium", "hard"):
        raise ValueError(["difficulty must be easy, medium or hard."])
    if not data["text"]:
        raise ValueError(["text is required."])
    opts, cfg = [], {}
    if t in ("single", "multiple", "true_false"):
        try:
            idx = {int(x) for x in correct.split(",") if x.strip()}
        except ValueError:
            raise ValueError(["correct must list option numbers, e.g. 1 or 1,3."])
        if t == "true_false" and not texts:
            texts = ["True", "False"]
        if any(i < 1 or i > len(texts) for i in idx):
            raise ValueError(["correct refers to an option that does not exist."])
        opts = [{"text": x, "is_correct": (i + 1) in idx} for i, x in enumerate(texts)]
    elif t == "ordering":
        opts = [{"text": x} for x in texts]
    elif t == "matching":
        for x in texts:
            if "|" not in x:
                raise ValueError(["matching options must look like left|right."])
            l, r = x.split("|", 1)
            opts.append({"text": l.strip(), "match_text": r.strip()})
    elif t == "fill_blank":
        cfg["answers"] = [[a.strip() for a in blank.split("|") if a.strip()] for blank in correct.split(";") if blank.strip()]
    elif t == "short":
        cfg["accepted"] = [a.strip() for a in correct.split("|") if a.strip()]
    data["options"], data["config"] = opts, cfg
    return data


def import_questions(owner, course, f, *, skip_invalid=False) -> dict:
    rows = _read_table(f)
    if not rows:
        raise ServiceError("The file has no rows.", "empty_file", 400)
    good, errors = [], []
    for n, row in enumerate(rows, start=2):  # row 1 is the header
        try:
            payload = validate_payload(_row_to_payload(row))
            payload["course"] = course
            good.append((n, payload))
        except ValueError as e:
            errors.append({"row": n, "errors": e.args[0]})
    if errors and not skip_invalid:
        raise ServiceError("The file has invalid rows. Nothing was imported.", "import_invalid", 400, {"errors": errors[:200], "total_errors": len(errors)})
    with transaction.atomic():
        created = [save_question(owner, p).pk for _, p in good]
    return {"created": len(created), "skipped": len(errors), "errors": errors[:200]}
