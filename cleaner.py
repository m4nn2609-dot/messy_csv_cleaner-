"""Messy CSV Cleaner - core logic (stdlib only).

Pipeline: decode -> find delimiter/header -> detect column types (header words,
then cell values, then user override) -> clean every cell -> merge spelling
variants -> drop duplicates -> emit cleaned CSV + a log of every change.
All behaviour is driven by an options dict, so rules can change without code edits.
"""
import csv, io, re, difflib
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal

MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
MON_ABBR = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
PLACEHOLDERS = {"n/a", "na", "null", "none", "nan", "-", "--", "nil", "#n/a", "unknown", "?"}
SERIAL_H = {"id", "#", "sr", "sr no", "sr.no", "s.no", "sno", "sl no", "serial", "index", "row"}
EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
KINDS = {"name", "phone", "date", "email", "text"}
DATE_LABEL = {"iso": "YYYY-MM-DD", "dmy": "DD/MM/YYYY", "dmy_dash": "DD-MM-YYYY",
              "dmony": "DD Mon YYYY", "mdy": "MM/DD/YYYY"}
DEFAULTS = dict(dayfirst=True, date_format="iso", phone_format="spaced", name_case="title",
                name_merge=True, name_threshold=0.88, dedupe=True, dedupe_cols=[],
                placeholders="typed", invalid_action="keep", text_case="keep",
                col_types={}, required=[])


def make_opts(user):
    u, o = (user or {}), dict(DEFAULTS)
    o["dayfirst"] = bool(u.get("dayfirst", True))
    for k, allowed in (("date_format", DATE_LABEL), ("phone_format", ("spaced", "compact", "dashed", "plain10")),
                       ("name_case", ("title", "upper", "lower", "keep")),
                       ("placeholders", ("typed", "all", "off")),
                       ("invalid_action", ("keep", "blank", "drop")),
                       ("text_case", ("keep", "title", "upper", "lower"))):
        if u.get(k) in allowed:
            o[k] = u[k]
    o["name_merge"] = bool(u.get("name_merge", True))
    o["dedupe"] = bool(u.get("dedupe", True))
    try:
        o["name_threshold"] = min(0.99, max(0.6, float(u.get("name_threshold", 0.88))))
    except (TypeError, ValueError):
        pass
    o["dedupe_cols"] = [str(x) for x in (u.get("dedupe_cols") or [])]
    o["required"] = [str(x) for x in (u.get("required") or [])]
    o["col_types"] = {str(k): v for k, v in (u.get("col_types") or {}).items() if v in KINDS}
    return o


def decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


# ------------------------------------------------------------ column types
def _tokens(h):
    return re.sub(r"[^a-z0-9]+", " ", h.lower()).split()


def detect_kind(header):
    h = header.lower()
    t = set(_tokens(h))
    if h.strip() in SERIAL_H or "id" in t:
        return None
    if re.search(r"e-?mail", h):
        return "email"
    if (("name" in h or "naam" in t) and "user" not in h) or \
            t & {"student", "customer", "employee", "candidate", "participant", "person"}:
        return "name"
    if t & {"phone", "mobile", "contact", "cell", "tel", "telephone", "whatsapp", "mob", "ph", "phno"} \
            or "phone" in h or "mobile" in h:
        return "phone"
    if t & {"date", "dob", "birth", "birthday", "joined", "created", "updated", "signup", "doj", "timestamp"} \
            or "date" in h or "birth" in h:
        return "date"
    return None


def sniff_kind(vals):
    v = [x for x in vals if x][:300]
    n = len(v)
    if n == 0:
        return None
    if sum(bool(EMAIL_RE.fullmatch(x)) for x in v) / n >= 0.6:
        return "email"
    ph = lambda x: bool(re.fullmatch(r"\+?[\d\s\-().]{9,20}", x)) and 10 <= len(re.sub(r"\D", "", x)) <= 13
    if sum(ph(x) for x in v) / n >= 0.6:
        return "phone"
    if sum(_parts(prep_date(x)) is not None for x in v) / n >= 0.6:
        return "date"
    return None


# ------------------------------------------------------------------- dates
TIME_RE = re.compile(r"[T\s,]+\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?\s*(?:[AaPp][Mm])?\s*(?:Z|[+-]\d{2}:?\d{2}|UTC|IST)?$")
WEEKDAY_RE = re.compile(r"^(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+", re.I)


def prep_date(s):
    return TIME_RE.sub("", WEEKDAY_RE.sub("", s.strip())).strip()


def _mk(y, m, d):
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _year(y):
    n = int(y)
    return n + (2000 if n <= 30 else 1900) if len(y) == 2 else n


def _parts(s):
    m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s)
    if m:
        return ("ymd", int(m[1]), int(m[2]), int(m[3]))
    m = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})", s)
    if m:
        return ("num", int(m[1]), int(m[2]), _year(m[3]))
    m = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?[\s\-/,.]+([A-Za-z]{3,9})\.?[\s\-/,.]+(\d{4}|\d{2})", s)
    if m and m[2][:3].lower() in MONTHS:
        return ("txt", _year(m[3]), MONTHS[m[2][:3].lower()], int(m[1]))
    m = re.fullmatch(r"([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4}|\d{2})", s)
    if m and m[1][:3].lower() in MONTHS:
        return ("txt", _year(m[3]), MONTHS[m[1][:3].lower()], int(m[2]))
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", s)
    if m:
        return ("ymd", int(m[1]), int(m[2]), int(m[3]))
    return None


def fmt_date(d, key):
    y = f"{d.year:04d}"
    if key == "dmy":
        return f"{d.day:02d}/{d.month:02d}/{y}"
    if key == "dmy_dash":
        return f"{d.day:02d}-{d.month:02d}-{y}"
    if key == "mdy":
        return f"{d.month:02d}/{d.day:02d}/{y}"
    if key == "dmony":
        return f"{d.day:02d} {MON_ABBR[d.month-1]} {y}"
    return f"{y}-{d.month:02d}-{d.day:02d}"


def column_date_pref(values, default_dayfirst):
    """Unambiguous evidence (a part > 12) decides DD/MM vs MM/DD for the whole column."""
    df = mf = 0
    for v in values:
        p = _parts(prep_date(v)) if v else None
        if p and p[0] == "num":
            a, b = p[1], p[2]
            if a > 12 >= b:
                df += 1
            elif b > 12 >= a:
                mf += 1
    if df and not mf:
        return True, True
    if mf and not df:
        return False, True
    return default_dayfirst, False


def parse_date(raw, dayfirst, evidence, f):
    """-> (date|None, status ok|ambiguous|invalid, note)"""
    s = prep_date(raw)
    notes = []
    if s != raw.strip():
        notes.append("time/weekday part dropped")
    if re.fullmatch(r"\d{5}(\.\d+)?", s):
        return date(1899, 12, 30) + timedelta(days=int(float(s))), "ok", "Excel serial number converted"
    p = _parts(s)
    if not p:
        return None, "invalid", "unrecognised date format"
    kind, a, b, c = p
    if kind in ("num", "txt") and re.search(r"[-/.\s,]\d{2}$", s):
        notes.append("two-digit year read as 19xx/20xx (00-30 = 2000s)")
    status = "ok"
    if kind in ("ymd", "txt"):
        d = _mk(a, b, c)
    else:
        y = c
        if a > 12 and b > 12:
            return None, "invalid", "neither part can be a month"
        if a > 12:
            day, mon = a, b
            notes.append("day > 12, so read as DD/MM")
        elif b > 12:
            day, mon = b, a
            notes.append("day > 12, so read as MM/DD")
        elif a == b:
            day, mon = a, b
        else:
            day, mon = (a, b) if dayfirst else (b, a)
            order = "DD/MM" if dayfirst else "MM/DD"
            if evidence:
                notes.append(f"read as {order} (other dates in this column prove that order)")
            else:
                d = _mk(y, mon, day)
                alt = _mk(y, day, mon)
                if not d:
                    return None, "invalid", "impossible calendar date"
                notes.insert(0, f"AMBIGUOUS: could be {f(d)} or {f(alt) if alt else 'n/a'}; assumed {order}")
                status = "ambiguous"
        d = _mk(y, mon, day)
    if not d:
        return None, "invalid", "impossible calendar date"
    return d, status, "; ".join(notes)


# ------------------------------------------------------------------ phones
def _phone_one(s):
    """-> ('in', ten_digits) | ('intl', '+digits') | (None, reason)"""
    s = re.sub(r"\(.*?[A-Za-z].*?\)", "", s)
    s = re.sub(r"(?i)\b(?:ext|extn|x)\.?\s*\d+\s*$", "", s).strip()
    if re.fullmatch(r"\d+(\.\d+)?[eE]\+?\d+", s):  # Excel scientific notation
        try:
            s = str(int(Decimal(s)))
        except Exception:
            pass
    plus = s.startswith("+")
    digits = re.sub(r"\D", "", s)
    if not digits:
        return None, "no digits found"
    if digits.startswith("00"):
        digits, plus = digits[2:], True
    if plus:
        if not digits.startswith("91"):
            return (("intl", "+" + digits) if 7 <= len(digits) <= 15
                    else (None, "international number has wrong length"))
        if len(digits) != 12:
            return None, f"+91 number should have 10 digits after the country code (found {len(digits)-2})"
        digits = digits[2:]
    elif len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    elif len(digits) == 13 and digits.startswith("091"):
        digits = digits[3:]
    if len(digits) == 10 and digits[0] in "6789":
        return "in", digits
    return None, f"not a valid Indian mobile number ({len(digits)} digits)"


def clean_phone(raw, fmt):
    """-> (value, status ok|invalid, note)"""
    parts = [p for p in re.split(r"\s*(?:/|;|,|&|\bor\b|\band\b)\s*", raw.strip()) if p.strip()] or [raw]
    last = "no digits found"
    for i, p in enumerate(parts):
        kind, val = _phone_one(p)
        if kind is None:
            last = val
            continue
        note = ""
        if len(parts) > 1:
            note = f"multiple numbers found ({raw.strip()}); kept the first valid one"
        if kind == "intl":
            return val, "ok", (note or "") + ("; " if note else "") + "non-Indian international number kept as-is"
        out = {"spaced": f"+91 {val[:5]} {val[5:]}", "compact": "+91" + val,
               "dashed": f"+91-{val[:5]}-{val[5:]}", "plain10": val}[fmt]
        return out, "ok", note
    return raw.strip(), "invalid", last


# ------------------------------------------------------------------- names
def _cap(tok):
    return re.sub(r"[^.\-']+", lambda m: m[0][:1].upper() + m[0][1:].lower(), tok)


def recase(s, case):
    if case == "upper":
        return s.upper()
    if case == "lower":
        return s.lower()
    if case == "title":
        return " ".join(_cap(t) for t in s.split(" "))
    return s


def clean_name(s, case):
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("\u2013", "-").replace("\u2014", "-")
    s = re.sub(r"[^\w\s.'\-]", "", s, flags=re.UNICODE)
    s = re.sub(r"\s+", " ", s).strip()
    return recase(s, case)


def spelling_map(names, thr):
    """Cluster near-identical names -> {variant: (canonical, ratio)}; canonical = most frequent."""
    counts, order = Counter(names), {}
    for n in names:
        if n and n not in order:
            order[n] = len(order)
    canon, mapping = {}, {}
    for n in sorted(order, key=lambda n: (-counts[n], order[n])):
        key = (n[0].lower(), len(n.split()))  # same first letter + same word count
        hit = None
        for c in canon.get(key, []):
            sm = difflib.SequenceMatcher(None, n.lower(), c.lower())
            if sm.real_quick_ratio() >= thr and sm.quick_ratio() >= thr:
                r = sm.ratio()
                if r >= thr:
                    hit = (c, r)
                    break
        if hit:
            mapping[n] = hit
        else:
            canon.setdefault(key, []).append(n)
    return mapping


# -------------------------------------------------------------------- main
def clean_csv(raw: bytes, user_opts=None):
    o = make_opts(user_opts)
    text = decode(raw)
    first = next((l for l in text.splitlines() if l.strip()), "")
    delim = max(",;\t|", key=lambda d: first.count(d))
    if first.count(delim) == 0:
        delim = ","
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
    rows = [(reader.line_num, r) for r in reader]
    if not rows:
        raise ValueError("The file is empty.")

    report = []

    def log(row, col, typ, before, after, note=""):
        report.append({"row": row, "column": col, "type": typ, "before": before, "after": after, "note": note})

    hi = next((i for i, (_, r) in enumerate(rows) if any(c.strip() for c in r)), None)
    if hi is None:
        raise ValueError("The file has no data.")
    for ln, _ in rows[:hi]:
        log(ln, "(row)", "blank_row_removed", "", "", "completely blank row removed")
    hline, hraw = rows[hi]
    headers = []
    for j, h in enumerate(hraw):
        nh = re.sub(r"\s+", " ", h).strip() or f"column_{j+1}"
        if nh != h:
            log(hline, "(header)", "whitespace", h, nh, "header cleaned")
        headers.append(nh)
    ncol = len(headers)

    body = []
    for ln, r in rows[hi + 1:]:
        if not any(c.strip() for c in r):
            log(ln, "(row)", "blank_row_removed", "", "", "completely blank row removed")
            continue
        if len(r) != ncol:
            log(ln, "(row)", "row_length", f"{len(r)} cells", f"{ncol} cells", "row padded/truncated to header width")
            r = (r + [""] * ncol)[:ncol]
        body.append((ln, r))

    col_vals = {j: [re.sub(r"\s+", " ", r[j]).strip() for _, r in body] for j in range(ncol)}
    kinds, sources = [], []
    for j, h in enumerate(headers):
        ov = o["col_types"].get(h)
        if ov:
            kinds.append(None if ov == "text" else ov); sources.append("manual")
        elif detect_kind(h):
            kinds.append(detect_kind(h)); sources.append("header")
        elif h.lower() not in SERIAL_H and sniff_kind(col_vals[j]):
            kinds.append(sniff_kind(col_vals[j])); sources.append("values")
        else:
            kinds.append(None); sources.append("none")
    serial = {j for j, h in enumerate(headers) if h.lower() in SERIAL_H}
    prefs = {j: column_date_pref(col_vals[j], o["dayfirst"]) for j in range(ncol) if kinds[j] == "date"}
    f = lambda d: fmt_date(d, o["date_format"])
    req = [j for j, h in enumerate(headers) if h in o["required"]]

    # ---- pass 1: per-cell cleaning
    cleaned = []
    for ln, r in body:
        out, dropped = [], []

        def bad(col, typ, orig, keepval, note):
            if o["invalid_action"] == "blank":
                log(ln, col, typ, orig, "", note + " - value cleared")
                return ""
            if o["invalid_action"] == "drop":
                log(ln, col, typ, orig, orig, note + " - row removed")
                dropped.append(col)
                return keepval
            log(ln, col, typ, orig, keepval, note + " - left unchanged, review")
            return keepval

        for j, cell in enumerate(r):
            col, kind = headers[j], kinds[j]
            v = re.sub(r"\s+", " ", cell).strip()
            if v != cell:
                log(ln, col, "whitespace", cell, v, "extra spaces/newlines trimmed")
            if v and v.lower() in PLACEHOLDERS and j not in serial and (
                    o["placeholders"] == "all" or (o["placeholders"] == "typed" and kind)):
                log(ln, col, "placeholder_blank", v, "", "placeholder text replaced with blank")
                v = ""
            if v and kind == "name":
                n = clean_name(v, o["name_case"])
                if n != v:
                    log(ln, col, "name_format", v, n, "name standardised")
                v = n
            elif v and kind == "email":
                n = re.sub(r"\s+", "", v.lower())
                if n.startswith("mailto:"):
                    n = n[7:]
                if n != v:
                    log(ln, col, "email_format", v, n, "email lower-cased / cleaned")
                v = bad(col, "email_invalid", v, n, "does not look like a valid email") \
                    if not EMAIL_RE.fullmatch(n) else n
            elif v and kind == "phone":
                n, st, note = clean_phone(v, o["phone_format"])
                if st == "invalid":
                    v = bad(col, "phone_invalid", v, n, note)
                else:
                    if n != v:
                        log(ln, col, "phone_format", v, n, note or "phone number standardised")
                    v = n
            elif v and kind == "date":
                df, ev = prefs[j]
                d, st, note = parse_date(v, df, ev, f)
                if st == "invalid":
                    v = bad(col, "date_invalid", v, v, note)
                else:
                    nv = f(d)
                    if nv != v or st == "ambiguous":
                        log(ln, col, "date_ambiguous" if st == "ambiguous" else "date_format", v, nv,
                            note or f"converted to {DATE_LABEL[o['date_format']]}")
                    v = nv
            elif v and kind is None and o["text_case"] != "keep" and j not in serial:
                n = recase(v, o["text_case"])
                if n != v:
                    log(ln, col, "text_format", v, n, f"text set to {o['text_case']} case")
                v = n
            out.append(v)
        if dropped:
            log(ln, "(row)", "row_removed", "", "", f"row removed: invalid value in {', '.join(dict.fromkeys(dropped))}")
            continue
        missing = [headers[j] for j in req if not out[j]]
        if missing:
            log(ln, "(row)", "row_removed", "", "", f"row removed: required column empty ({', '.join(missing)})")
            continue
        cleaned.append((ln, out))

    # ---- pass 2: spelling variations in name columns
    if o["name_merge"]:
        for j in range(ncol):
            if kinds[j] != "name":
                continue
            mp = spelling_map([x[j] for _, x in cleaned if x[j]], o["name_threshold"])
            for ln, x in cleaned:
                if x[j] in mp:
                    c, ratio = mp[x[j]]
                    log(ln, headers[j], "name_spelling", x[j], c,
                        f"spelling variation merged into most common form ({ratio:.0%} similar)")
                    x[j] = c

    # ---- pass 3: duplicates (after cleaning, so near-duplicates are caught)
    if o["dedupe"]:
        use = [j for j, h in enumerate(headers) if h in o["dedupe_cols"]] if o["dedupe_cols"] \
            else [j for j in range(ncol) if j not in serial]
        use = use or list(range(ncol))
        seen, final = {}, []
        for ln, x in cleaned:
            key = tuple(x[j].casefold() for j in use)
            if key in seen:
                log(ln, "(row)", "duplicate_removed", "", "",
                    f"duplicate of row {seen[key]} (same {', '.join(headers[j] for j in use)})")
                continue
            seen[key] = ln
            final.append((ln, x))
    else:
        final = cleaned

    report.sort(key=lambda e: (e["row"], e["column"]))
    buf, rbuf = io.StringIO(), io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(headers)
    w.writerows(x for _, x in final)
    rw = csv.writer(rbuf, lineterminator="\n")
    rw.writerow(["csv_row", "column", "change_type", "before", "after", "note"])
    rw.writerows([e["row"], e["column"], e["type"], e["before"], e["after"], e["note"]] for e in report)

    counts = Counter(e["type"] for e in report)
    return {
        "headers": headers, "kinds": kinds, "kind_sources": sources,
        "rows": [x for _, x in final], "row_numbers": [ln for ln, _ in final],
        "report": report, "cleaned_csv": buf.getvalue(), "report_csv": rbuf.getvalue(),
        "summary": {
            "rows_in": len(rows) - hi - 1, "rows_out": len(final),
            "total_changes": len(report), "by_type": dict(counts),
            "needs_review": sum(counts[t] for t in ("date_ambiguous", "date_invalid", "phone_invalid", "email_invalid")),
        },
    }


SAMPLE = """id,Full Name,Phone,Joined On,Email,City
1,  priya   sharma ,9876543210,03/04/2026,Priya@Mail.com,Prayagraj
2,Rahul Verma,+91 98765 43211,13/04/2026,rahul@mail.com,Lucknow
3,,,,,
4,PRIYA SHARMA,+91-98765-43210,2026-04-03,priya@mail.com,Prayagraj
5,Rahul Varma,098765 43211,"April 13, 2026",rahul@mail.com,lucknow
6,Anita D'souza,91 9123456780,5 Jan 2026,anita@mail.com,Delhi
7,Sunil Gupta,12345,31/02/2026,sunil@@mail,Kanpur
8,Anita D'Souza,9123456780,05-01-2026,anita@mail.com,Delhi
9,Vikram Singh,N/A,07/08/26,vikram@mail.com,Varanasi
,,,,,
10,Neha Rao,+1 415 555 2671,2026/12/25,neha@mail.com,Mumbai
"""
