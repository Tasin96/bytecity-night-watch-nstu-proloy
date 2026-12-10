"""Deterministic outcome parser and Rule Language §1.7 condition parser.

Used unconditionally for outcome extraction (closed vocabulary) and as a
zero-latency fallback / offline compiler when no LLM API key is configured
or when an LLM call fails or times out.
"""

from __future__ import annotations

import re
from typing import Any

from nightwatch.keywords import FEATURE_SPECS, is_strict_int

_QUOTE_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')

_WORD_NUMS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
}


def mask_quotes(text: str) -> tuple[str, list[str]]:
    """Replace double-quoted strings with __Q0__, __Q1__, ... preserving exact contents."""
    quotes: list[str] = []

    def _repl(m: re.Match[str]) -> str:
        raw = m.group(1).replace('\\"', '"').replace("\\\\", "\\")
        idx = len(quotes)
        quotes.append(raw)
        return f"__Q{idx}__"

    # Mask quoted literals BEFORE normalizing curly apostrophes in unquoted prose
    masked = _QUOTE_RE.sub(_repl, text).replace("’", "'")
    return masked, quotes


def parse_outcome(text: str) -> dict[str, Any]:
    """Deterministically extract decision, reason, freeze, and stop from rule text."""
    masked, _ = mask_quotes(text)
    # Strip quoted literals so memo words never trigger outcome matching.
    cleaned = re.sub(r"__Q\d+__", " ", masked)
    low = cleaned.lower()

    dec_matches = set(re.findall(r"\b(approve|hold|decline)\b", low))
    decision = next(iter(dec_matches)).upper() if len(dec_matches) == 1 else None

    reasons = [
        ("account takeover", "ACCOUNT_TAKEOVER"),
        ("mule activity", "MULE_ACTIVITY"),
        ("social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
        ("card testing", "CARD_TESTING"),
        ("dormant reactivation", "DORMANT_REACTIVATION"),
        ("no fraud reason", "NONE"),
    ]
    reason = next((code for phrase, code in reasons if phrase in low), None)

    freeze = bool(re.search(r"\bfreez(?:e|es|ing)\s+the\s+account\b", low)) and (decision == "DECLINE")
    stop_true = (
        "don't check any further rules" in low
        or "do not check any further rules" in low
        or "don't check further rules" in low
        or "do not check further rules" in low
    )
    stop_false = "keep checking the rest" in low
    stop: bool | None = True if stop_true else (False if stop_false else None)

    return {
        "decision": decision,
        "reason": reason,
        "freeze": freeze,
        "stop": stop,
    }


def _strip_outcome_for_condition(masked: str) -> str:
    """Isolate the condition portion of a rule text (with quotes already masked)."""
    s = masked.strip()

    # Strip trailing stop sentence / clause
    s = re.sub(
        r"(?:[,.]?\s*(?:once|when|if)\s+(?:this rule|that rule|this|that|it)\s+matches)?[,.]?\s*(?:and\s+)?"
        r"(?:don't|do not)\s+check\s+(?:any\s+)?further\s+rules\.?\s*$",
        "",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(
        r"(?:[,.]?\s*(?:once|when|if)\s+(?:this rule|that rule|this|that|it)\s+matches)?[,.]?\s*(?:and\s+)?"
        r"keep\s+checking\s+the\s+rest\.?\s*$",
        "",
        s,
        flags=re.IGNORECASE,
    )

    # Outcome-first pattern: "Decline it as ... when/if <cond>"
    m_lead = re.match(
        r"^(?:approve|hold|decline)\b.*?"
        r"(?:account takeover|mule activity|social engineering scam|card testing|dormant reactivation|no fraud reason)"
        r"(?:\s*,?\s*(?:and\s+)?freeze the account)?\s*(?:,?\s*(?:when|if)\s+)(.+)$",
        s,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if m_lead:
        s = m_lead.group(1).strip()
    else:
        # Outcome-last pattern: "... , then decline it as ..."
        s = re.sub(
            r",?\s*(?:then\s+)?(?:approve|hold|decline)\b.*?"
            r"(?:account takeover|mule activity|social engineering scam|card testing|dormant reactivation|no fraud reason)"
            r"(?:\s*,?\s*(?:and\s+)?freeze the account)?\s*\.?\s*$",
            "",
            s,
            flags=re.IGNORECASE | re.DOTALL,
        )

    s = s.strip().rstrip(".").rstrip(",").strip()
    s = re.sub(r"\blog-in(s?)\b", r"login\1", s, flags=re.IGNORECASE)
    if re.match(r"^(?:if|when)\s+", s, flags=re.IGNORECASE):
        s = re.sub(r"^(?:if|when)\s+", "", s, count=1, flags=re.IGNORECASE).strip()

    return s


_LIST_PAT = (
    r"(?:is one of(?:\s+these)?|is none of(?:\s+these)?|contains any of(?:\s+these)?(?:\s*\(?\s*ignoring case\s*\)?|\s*,\s*ignoring case)?)\s*:?\s*"
    r"(?:the string __Q\d+__|the number -?\d+|__Q\d+__|an empty list of (?:values|strings)(?:\s*,\s*ignoring case)?(?:,\s*which is never true)?|"
    r"NPSB|BEFTN|RTGS|INTERNAL|ONLINE|POS|FRAUD|LEGIT|"
    r"STUDENT|SALARIED|BUSINESS|ELDERLY|EXPAT_FAMILY|GENERAL|"
    r"18-25|26-35|36-45|46-59|60\+|-?\d+|true|false)"
    r"(?:\s*(?:,|\s+or\s+|\s+and\s+|,\s*or\s+|,\s*and\s+)\s*"
    r"(?:the string __Q\d+__|the number -?\d+|__Q\d+__|"
    r"NPSB|BEFTN|RTGS|INTERNAL|ONLINE|POS|FRAUD|LEGIT|"
    r"STUDENT|SALARIED|BUSINESS|ELDERLY|EXPAT_FAMILY|GENERAL|"
    r"18-25|26-35|36-45|46-59|60\+|-?\d+|true|false))*"
)


def _split_top_level(s: str, sep_kind: str) -> list[str]:
    """Split s by top-level 'and' or 'or' while respecting parentheses, lists, and both/either nesting."""
    # Protect internal phrases that contain 'or' / 'and' inside single atoms
    protected: list[str] = []

    def _stash(m: re.Match[str]) -> str:
        idx = len(protected)
        protected.append(m.group(0))
        return f"__P{idx}__"

    work = s
    # Protect parentheticals like (transfers, MFS cash-outs, card payments or bill payments)
    work = re.sub(r"\([^)]*\)", _stash, work)
    # Protect boundary/missing/noun-phrase "or" phrases from Rule Language §2
    work = re.sub(
        r"\b(?:or more|or less|missing or null|absent or null|city or district|cities or districts|"
        r"online or (?:at a )?point of sale|NPSB, BEFTN, RTGS or INTERNAL)\b",
        _stash,
        work,
        flags=re.IGNORECASE,
    )
    # Protect event type pairs inside feature descriptions
    work = re.sub(
        r"\b(?:transfers? or MFS cash-outs?|transfers? or logins?|logins? or transfers?|"
        r"transfers?, MFS cash-outs?, card payments? or bill payments?)\b",
        _stash,
        work,
        flags=re.IGNORECASE,
    )
    # Protect list literals after 'is one of', 'is none of', 'contains any of these, ignoring case:'
    work = re.sub(_LIST_PAT, _stash, work, flags=re.IGNORECASE)

    tokens = re.split(r"(\s+)", work)
    parts: list[str] = []
    buf: list[str] = []
    stack: list[str] = []  # tracks expected closing 'and' (from 'both') or 'or' (from 'either')
    i = 0

    def _word(tok: str) -> str:
        return tok.lower().strip(",:.")

    while i < len(tokens):
        tok = tokens[i]
        w = _word(tok)

        if w == "both":
            stack.append("and")
            buf.append(tok)
            i += 1
            continue
        if w == "either":
            stack.append("or")
            buf.append(tok)
            i += 1
            continue

        if stack and w == stack[-1]:
            stack.pop()
            buf.append(tok)
            i += 1
            continue

        is_sep = not stack and w == sep_kind

        if is_sep:
            part = "".join(buf).strip(" ,.")
            if part:
                parts.append(part)
            buf = []
            j = i + 1
            rest_preview = "".join(tokens[j : min(j + 14, len(tokens))])
            m_ontop = re.match(
                r"^\s*(?:on top of (?:both|all) of those|also)\s*",
                rest_preview,
                flags=re.IGNORECASE,
            )
            if m_ontop:
                consumed = 0
                target_len = len(m_ontop.group(0))
                while j < len(tokens) and consumed < target_len:
                    consumed += len(tokens[j])
                    j += 1
                i = j - 1
        else:
            buf.append(tok)
        i += 1

    tail = "".join(buf).strip(" ,.")
    if tail:
        parts.append(tail)

    def _unstash(p: str) -> str:
        for _ in range(3):
            p = re.sub(r"__P(\d+)__", lambda m: protected[int(m.group(1))], p)
        return p.strip(" ,.")

    return [_unstash(p) for p in parts if p]


def _parse_group_or_atom(s: str, quotes: list[str]) -> dict[str, Any] | None:
    s = s.strip().rstrip(".").strip()
    if not s:
        return None
    low = s.lower()

    # Empty condition lists
    if re.search(r"\ball of an empty list of conditions\b", low):
        return {"all": []}
    if re.search(r"\bany(?: one)? of an empty list of conditions\b", low):
        return {"any": []}

    # Spoken count prefix: "three things come together: ..." or "all of these: ..."
    m_all_colon = re.match(
        r"^(?:(?:all|every(?: one)?) of (?:these|the following)|"
        r"(?:two|three|four|five|six|seven|eight|\d+)\s+things(?:\s+come together)?)\s*:\s*(.+)$",
        s,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if m_all_colon:
        inner = m_all_colon.group(1).strip()
        items = _split_list_items(inner)
        if len(items) > 1:
            children = [_parse_group_or_atom(x, quotes) for x in items]
            if all(c is not None for c in children):
                return {"all": children}  # type: ignore[dict-item]

    m_any_colon = re.match(
        r"^(?:any(?:\s+one)? of (?:these|the following)|at least one of these)\s*:\s*(.+)$",
        s,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if m_any_colon:
        inner = m_any_colon.group(1).strip()
        items = _split_list_items(inner)
        if len(items) > 1:
            children = [_parse_group_or_atom(x, quotes) for x in items]
            if all(c is not None for c in children):
                return {"any": children}  # type: ignore[dict-item]

    # Top-level OR/AND split (skip only when "it is not the case that" wraps a colon group directly)
    not_colon_group = bool(
        re.match(
            r"^it is not the case that\s+(?:(?:all|every(?: one)?) of (?:these|the following)|"
            r"any(?:\s+one)? of (?:these|the following)|at least one of these|"
            r"(?:two|three|four|five|six|seven|eight|\d+)\s+things(?:\s+come together)?)\s*:",
            low,
        )
    )
    if not not_colon_group:
        or_parts = _split_top_level(s, "or")
        if len(or_parts) > 1:
            children = [_parse_group_or_atom(p, quotes) for p in or_parts]
            if all(c is not None for c in children):
                return {"any": children}  # type: ignore[dict-item]

        and_parts = _split_top_level(s, "and")
        if len(and_parts) > 1:
            children = [_parse_group_or_atom(p, quotes) for p in and_parts]
            if all(c is not None for c in children):
                return {"all": children}  # type: ignore[dict-item]

    # "it is not the case that ..."
    m_not = re.match(r"^it is not the case that\s+(.+)$", s, flags=re.IGNORECASE | re.DOTALL)
    if m_not:
        inner = _parse_group_or_atom(m_not.group(1).strip(), quotes)
        if inner is not None:
            return {"not": inner}

    # "both A and B"
    m_both = re.match(r"^both\s+(.+)$", s, flags=re.IGNORECASE | re.DOTALL)
    if m_both:
        parts = _split_top_level(m_both.group(1).strip(), "and")
        if len(parts) > 1:
            children = [_parse_group_or_atom(p, quotes) for p in parts]
            if all(c is not None for c in children):
                return {"all": children}  # type: ignore[dict-item]

    # "either A or B"
    m_either = re.match(r"^either\s+(.+)$", s, flags=re.IGNORECASE | re.DOTALL)
    if m_either:
        parts = _split_top_level(m_either.group(1).strip(), "or")
        if len(parts) > 1:
            children = [_parse_group_or_atom(p, quotes) for p in parts]
            if all(c is not None for c in children):
                return {"any": children}  # type: ignore[dict-item]

    return _parse_atom(s, quotes)


def _split_list_items(inner: str) -> list[str]:
    """Split a colon-list body by ';', top-level 'and'/'or', or top-level commas."""
    if ";" in inner:
        parts = [p.strip(" ,.") for p in inner.split(";") if p.strip(" ,.")]
        if len(parts) > 1:
            return parts

    and_parts = _split_top_level(inner, "and")
    if len(and_parts) > 1:
        expanded: list[str] = []
        for idx, p in enumerate(and_parts):
            if idx < len(and_parts) - 1 and "," in p:
                expanded.extend(_split_top_level_commas(p))
            else:
                expanded.append(p)
        return [x.strip(" ,.") for x in expanded if x.strip(" ,.")]

    or_parts = _split_top_level(inner, "or")
    if len(or_parts) > 1:
        expanded_or: list[str] = []
        for idx, p in enumerate(or_parts):
            if idx < len(or_parts) - 1 and "," in p:
                expanded_or.extend(_split_top_level_commas(p))
            else:
                expanded_or.append(p)
        return [x.strip(" ,.") for x in expanded_or if x.strip(" ,.")]

    return _split_top_level_commas(inner)


def _split_top_level_commas(s: str) -> list[str]:
    """Split on commas outside parentheses and value lists."""
    protected: list[str] = []

    def _stash(m: re.Match[str]) -> str:
        idx = len(protected)
        protected.append(m.group(0))
        return f"__C{idx}__"

    work = re.sub(r"\([^)]*\)", _stash, s)
    work = re.sub(_LIST_PAT, _stash, work, flags=re.IGNORECASE)
    raw_parts = [p.strip() for p in work.split(",") if p.strip()]
    out: list[str] = []
    for p in raw_parts:
        p = re.sub(r"__C(\d+)__", lambda m: protected[int(m.group(1))], p)
        p = re.sub(r"^(?:and|or)\s+", "", p, flags=re.IGNORECASE).strip()
        if p:
            out.append(p)
    return out


def _parse_value_token(tok: str, quotes: list[str]) -> Any:
    t = tok.strip().rstrip(".,").strip()
    m_num = re.match(r"^the number\s+(-?\d+)$", t, flags=re.IGNORECASE)
    if m_num:
        return int(m_num.group(1))
    m_str = re.match(r"^the string\s+__Q(\d+)__$", t, flags=re.IGNORECASE)
    if m_str:
        return quotes[int(m_str.group(1))]
    m_q = re.match(r"^__Q(\d+)__$", t)
    if m_q:
        return quotes[int(m_q.group(1))]
    low = t.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low == "null":
        return None
    if re.match(r"^-?\d+$", t):
        return int(t)
    # Enum plain words
    enum_map = {
        "npsb": "NPSB",
        "beftn": "BEFTN",
        "rtgs": "RTGS",
        "internal": "INTERNAL",
        "online": "ONLINE",
        "pos": "POS",
        "point of sale": "POS",
        "fraud": "FRAUD",
        "legit": "LEGIT",
        "student": "STUDENT",
        "students": "STUDENT",
        "salaried": "SALARIED",
        "business": "BUSINESS",
        "elderly": "ELDERLY",
        "expat_family": "EXPAT_FAMILY",
        "expat family": "EXPAT_FAMILY",
        "general": "GENERAL",
        "18-25": "18-25",
        "26-35": "26-35",
        "36-45": "36-45",
        "46-59": "46-59",
        "60+": "60+",
        "login": "LOGIN",
        "device change": "DEVICE_CHANGE",
        "sim swap": "SIM_SWAP",
        "password reset": "PASSWORD_RESET",
        "beneficiary add": "BENEFICIARY_ADD",
        "transfer": "TRANSFER",
        "mfs cash-out": "MFS_CASHOUT",
        "card payment": "CARD_TXN",
        "bill payment": "BILL_PAY",
        "salary credit": "SALARY_CREDIT",
        "incoming remittance": "REMITTANCE_IN",
        "analyst verdict": "ANALYST_VERDICT",
    }
    return enum_map.get(low, t)


def _parse_value_list(raw: str, quotes: list[str]) -> list[Any]:
    if re.search(r"\bempty list\b", raw, flags=re.IGNORECASE):
        return []
    # Split by commas or 'and' / 'or'
    cleaned = re.sub(r"\s+(?:and|or)\s+", ",", raw, flags=re.IGNORECASE)
    items = [x.strip() for x in cleaned.split(",") if x.strip()]
    return [_parse_value_token(it, quotes) for it in items]


def _extract_op_and_value(clause: str, quotes: list[str]) -> tuple[str, Any, str]:
    """Return (op, value, subject_hint) from an atomic clause using rightmost predicate."""
    # Terminal "is missing or null" must end the clause (so inner `whose first_seen is missing or null` doesn't hijack)
    m_missing = re.search(r"\bis missing or null\s*$", clause, flags=re.IGNORECASE)
    if m_missing:
        return "is_missing", None, clause[: m_missing.start()]

    # List / containment operators never appear inside `whose ...` filters; match them before trailing `is/equals`
    for op_name, pat in (
        ("contains_any", r"\bcontains any of(?:\s+these)?(?:\s*\(?\s*ignoring case\s*\)?|\s*,\s*ignoring case)?\s*:?\s*(.+)$"),
        ("not_in", r"\bis none of(?:\s+these)?\s*:?\s*(.+)$"),
        ("in", r"\bis one of(?:\s+these)?\s*:?\s*(.+)$"),
    ):
        m_list = re.search(pat, clause, flags=re.IGNORECASE)
        if m_list:
            subj = clause[: m_list.start()]
            vals = _parse_value_list(m_list.group(1), quotes)
            if op_name == "contains_any":
                return "contains_any", [str(v) for v in vals], subj
            return op_name, vals, subj

    # Numeric comparison candidates: (start, end, op_name, val)
    num_candidates: list[tuple[int, int, str, int]] = []
    for pat, op_name in (
        (r"(-?\d+)\s*(?:taka|minutes?|days?|times?|%)?\s*(?:ago\s+)?or more\b", "gte"),
        (r"\bat least\s+(-?\d+)\b", "gte"),
        (r"(-?\d+)\s*(?:taka|minutes?|days?|times?|%)?\s*(?:ago\s+)?or less\b", "lte"),
        (r"\b(?:no more than|at most)\s+(-?\d+)\b", "lte"),
        (r"\bmore than\s+(-?\d+)\b", "gt"),
        (r"\bless than\s+(-?\d+)\b", "lt"),
    ):
        for m in re.finditer(pat, clause, flags=re.IGNORECASE):
            num_candidates.append((m.start(), m.end(), op_name, int(m.group(1))))

    best_num = max(num_candidates, key=lambda x: x[1]) if num_candidates else None

    # Equality/inequality predicates ranked by (start_pos, specificity) so inner `whose ...` clauses never hijack
    tail_candidates: list[tuple[int, int, str, str]] = []
    tail_specs = (
        (3, "neq", r"\b(?:is not equal to|is something other than|does not equal)\s+"),
        (2, "eq", r"\b(?:is equal to|equals)\s+"),
        (1, "eq", r"\b(?:is|was)\s+(?!(?:at least|at most|no more than|more than|less than|one of|none of|not equal to|something other than|missing or null)\b)"),
    )
    for spec_rank, op_name, pat in tail_specs:
        for m in re.finditer(pat, clause, flags=re.IGNORECASE):
            tail_candidates.append((m.start(), spec_rank, op_name, clause[m.end() :]))

    best_tail = max(tail_candidates, key=lambda x: (x[0], x[1])) if tail_candidates else None

    # A numeric comparison wins unless a distinct outer eq/neq predicate begins strictly AFTER its match end
    if best_num is not None:
        if best_tail is None or best_tail[0] < best_num[1]:
            return best_num[2], best_num[3], clause

    if best_tail is not None:
        start_pos, _, op_name, raw_val = best_tail
        return op_name, _parse_value_token(raw_val, quotes), clause[:start_pos]

    return "eq", None, clause


def _infer_fact_and_refine(clause: str, op: str, val: Any, quotes: list[str]) -> dict[str, Any] | None:
    """Map an atomic clause to an exact Rule Language leaf condition."""
    low = clause.lower()

    # Extract window minutes from "in/over/for/during/within the (last/past) N minutes (before)"
    m_win = re.search(r"\b(?:in|over|for|during|within) the (?:last |past )?(\d+) minutes?(?: before)?\b", low)
    win_n = int(m_win.group(1)) if m_win else None
    counts_current = (
        ("also counts" in low or "including this" in low or "including the current" in low)
        and "does not count" not in low
        and "doesn't count" not in low
    )

    # --- 1. Feature family matches ---
    if "sim" in low and ("swapped" in low or "sim swap" in low):
        if "minutes ago" in low or "latest sim swap" in low or "mins_since_sim_swap" in low or "since" in low:
            return {"fact": "f.mins_since_sim_swap", "op": op, "value": val}

    if "device change" in low or "moved the account from an old device" in low:
        if "minutes ago" in low or "since" in low:
            return {"fact": "f.mins_since_device_change", "op": op, "value": val}
        if "new device" in low or "device after" in low:
            return {"fact": "f.new_device", "op": op, "value": val}

    if "password reset" in low or "password was reset" in low:
        if "method" in low or "how the password was reset" in low:
            if "earlier" in low or "latest" in low or "last" in low:
                return {"fact": "f.last_reset_method", "op": op, "value": val}
            return {"fact": "event.method", "op": op, "value": val}
        if "minutes ago" in low or "since" in low:
            return {"fact": "f.mins_since_reset", "op": op, "value": val}

    is_failed_login = (
        "failed to log in" in low
        or "failed login" in low
        or "unsuccessful login" in low
        or ("login" in low and ("success equals false" in low or "success is false" in low or "did not work" in low or "did not succeed" in low or "worked is false" in low))
    )
    if is_failed_login:
        if "same device" in low:
            if win_n == 30 or win_n is None:
                return {"fact": "f.dev_fail_30m", "op": op, "value": val}
            return {"fact": f"unknown.dev_fail_{win_n}m", "op": op, "value": val}
        if win_n is not None:
            cand = "f.failed_25m" if win_n == 25 else f"f.failed_logins_{win_n}m"
            fact = cand if cand in FEATURE_SPECS else f"unknown.failed_logins_{win_n}m"
            return {"fact": fact, "op": op, "value": val}
        if "minutes ago" in low or "since" in low:
            return {"fact": "f.mins_since_fail", "op": op, "value": val}

    if (
        "succeeded" in low
        or "successful login" in low
        or "logged in" in low
        or ("login" in low and ("success equals true" in low or "success is true" in low or "worked is true" in low or "worked equals true" in low))
    ) and ("minutes ago" in low or "since" in low):
        return {"fact": "f.mins_since_login", "op": op, "value": val}

    has_distinct = ("different" in low or "distinct" in low or "unique" in low)

    if has_distinct and ("customer" in low or "people" in low) and "same device" in low:
        if win_n in (60, None):
            return {"fact": "f.dev_people_60m", "op": op, "value": val}
        return {"fact": f"unknown.dev_people_{win_n}m", "op": op, "value": val}

    if has_distinct and "device" in low and "same device" not in low:
        if win_n in (60, None):
            return {"fact": "f.devices_60m", "op": op, "value": val}
        return {"fact": f"unknown.devices_{win_n}m", "op": op, "value": val}

    if "same device" in low and "10000" in low:
        if win_n in (60, None):
            return {"fact": "f.dev_big_60m", "op": op, "value": val}
        return {"fact": f"unknown.dev_big_{win_n}m", "op": op, "value": val}

    if (
        "outgoing payment" in low
        or "outgoing transaction" in low
        or ("transfer" in low and "mfs cash-out" in low and "bill payment" in low)
    ):
        if "minutes ago" in low or "since" in low:
            return {"fact": "f.mins_since_out", "op": op, "value": val}
        if "sum" in low or "total" in low:
            if win_n == 30 and counts_current:
                return {"fact": "f.out_sum_30m_inc", "op": op, "value": val}
            cand = f"f.out_sum_{win_n}m" if win_n else "unknown.out_sum"
            return {"fact": cand if cand in FEATURE_SPECS else f"unknown.out_sum_{win_n}m", "op": op, "value": val}
        if win_n is not None:
            cand = "f.out_cnt_60m" if win_n == 60 else f"f.out_count_{win_n}m"
            return {"fact": cand if cand in FEATURE_SPECS else f"unknown.out_count_{win_n}m", "op": op, "value": val}

    if ("sum" in low or "total" in low) and "transfer" in low and "login" in low:
        return {"fact": "f.cust_amt_60m" if win_n in (60, None) else f"unknown.cust_amt_{win_n}m", "op": op, "value": val}

    if ("never paid" in low or "new payee" in low or "first_seen" in low or "first seen" in low or "first paid" in low) and ("sum" in low or "total" in low) and "transfer" in low:
        if win_n in (90, None):
            return {"fact": "f.out_new_sum_90m", "op": op, "value": val}
        return {"fact": f"unknown.out_new_sum_{win_n}m", "op": op, "value": val}

    is_max_word = any(w in low for w in ("largest", "maximum", "highest", "max"))

    if is_max_word and "transfer" in low and ("earlier" in low or win_n is not None):
        if win_n in (60, None):
            return {"fact": "f.tr_max_60m", "op": op, "value": val}
        return {"fact": f"unknown.tr_max_{win_n}m", "op": op, "value": val}

    if ("bill payment" in low or "bills" in low) and win_n is not None:
        return {"fact": "f.bills_20m" if win_n == 20 else f"unknown.bills_{win_n}m", "op": op, "value": val}

    if "mfs" in low or "agent" in low or "cash-out" in low or "cash out" in low:
        if has_distinct and "agent" in low:
            return {"fact": "f.agents_90m" if win_n in (90, None) else f"unknown.agents_{win_n}m", "op": op, "value": val}
        if is_max_word and ("earlier" in low or win_n is not None):
            return {"fact": "f.cash_max_45m" if win_n in (45, None) else f"unknown.cash_max_{win_n}m", "op": op, "value": val}
        if win_n is not None:
            if "same customer" in low:
                return {"fact": "f.cash_count_60m" if win_n == 60 else f"unknown.cash_count_{win_n}m", "op": op, "value": val}
            return {"fact": "f.cashouts_10m" if win_n == 10 else f"unknown.cashouts_{win_n}m", "op": op, "value": val}

    if "same card" in low or "this card" in low or ("card payment" in low and ("earlier" in low or win_n is not None or is_max_word)):
        if is_max_word:
            if win_n == 120 or (win_n not in (30,) and counts_current and win_n is None):
                return {"fact": "f.card_max_120m", "op": op, "value": val}
            return {"fact": "f.card_max_30m" if win_n in (30, None) else f"unknown.card_max_{win_n}m", "op": op, "value": val}
        if "100" in low and ("at most 100" in low or "100 taka or less" in low or "100 or less" in low or "no more than 100" in low):
            if win_n in (10, None):
                return {"fact": "f.small_card_10m", "op": op, "value": val}
            return {"fact": f"unknown.small_card_{win_n}m", "op": op, "value": val}
        win_map = {5: "f.card_cnt_5m", 10: "f.card_count_10m", 15: "f.card_txn_15m", 30: "f.card_30m"}
        if win_n in win_map:
            return {"fact": win_map[win_n], "op": op, "value": val}
        if win_n is not None:
            return {"fact": f"unknown.card_{win_n}m", "op": op, "value": val}

    if "same payee" in low and (has_distinct or "senders" in low or "accounts" in low or "payers" in low):
        if win_n == 15:
            return {"fact": "f.senders_15m", "op": op, "value": val}
        if win_n == 30:
            return {"fact": "f.cp_senders_30m", "op": op, "value": val}
        if win_n == 60:
            if not counts_current and ("does not count" in low or "doesn't count" in low or "earlier" in low):
                return {"fact": "f.payers_60m", "op": op, "value": val}
            return {"fact": "f.senders_to_cp_60m", "op": op, "value": val}
        if win_n is not None:
            return {"fact": f"unknown.cp_senders_{win_n}m", "op": op, "value": val}

    if ("last" in low or "latest" in low or "earlier" in low or "previous" in low or "most recent" in low) and "memo" in low:
        if "mfs" in low or "outgoing" in low or "cash-out" in low or "cash out" in low:
            return {"fact": "f.last_out_memo", "op": op, "value": val}
        return {"fact": "f.last_memo", "op": op, "value": val}

    # --- 2. Built-in facts ---
    if "balance" in low or "could still spend" in low:
        return {"fact": "account.balance", "op": op, "value": val}

    if "hour" in low and "dhaka" in low:
        return {"fact": "txn.hour", "op": op, "value": val}

    explicit_typed = ("the string " in low) or ("the number " in low) or bool(re.search(r"__Q\d+__", clause))

    if ("usual city" in low or "home" in low) and ("made" in low or "matches" in low or "same as" in low or "exactly customer" in low):
        if not explicit_typed and not isinstance(val, bool):
            val = "not" not in low
        return {"fact": "txn.geo_is_home", "op": op, "value": val}

    if "monthly" in low and any(w in low for w in ("percent", "%", "pct", "ratio", "times 100")):
        return {"fact": "txn.amount_pct_of_monthly_avg", "op": op, "value": val}

    if "never paid before" in low or "payee is new" in low or "new payee" in low or "first_seen is null" in low:
        if not explicit_typed and not isinstance(val, bool) and val is None:
            val = True
        elif not explicit_typed and isinstance(val, str) and (
            val.lower() == "new" or "never paid" in val.lower() or "new payee" in val.lower()
        ):
            val = True
        return {"fact": "counterparty.is_new", "op": op, "value": val}

    if "first paid this payee" in low and "days" in low:
        return {"fact": "counterparty.first_seen_days", "op": op, "value": val}

    if "confirmed" in low and "fraudster" in low:
        if not explicit_typed and not isinstance(val, bool):
            val = True
        return {"fact": "counterparty.confirmed_fraud", "op": op, "value": val}

    if "added this payee as a beneficiary" in low or ("beneficiary" in low and ("since" in low or "minutes" in low)):
        return {"fact": "counterparty.mins_since_beneficiary_add", "op": op, "value": val}

    # --- 3. Event fields ---
    if "average monthly" in low:
        return {"fact": "event.customer.avg_monthly_out", "op": op, "value": val}
    if "amount" in low:
        return {"fact": "event.amount", "op": op, "value": val}
    if "memo" in low:
        return {"fact": "event.memo", "op": op, "value": val}
    if "rail" in low or "rtgs" in low or "npsb" in low or "beftn" in low or "internal" in low:
        if op in ("eq", "neq"):
            if not explicit_typed and val not in ("RTGS", "NPSB", "BEFTN", "INTERNAL"):
                val = None
            if val is None:
                for r in ("RTGS", "NPSB", "BEFTN", "INTERNAL"):
                    if r.lower() in low:
                        val = r
                        break
        return {"fact": "event.rail", "op": op, "value": val}
    if "entry mode" in low or "how the card was used" in low or "point of sale" in low or "online" in low:
        if op in ("eq", "neq"):
            if not explicit_typed and val not in ("ONLINE", "POS"):
                val = None
            if val is None:
                val = "ONLINE" if "online" in low else ("POS" if "point of sale" in low or "pos" in low else None)
        return {"fact": "event.entry_mode", "op": op, "value": val}
    if "merchant" in low:
        if "country" in low:
            return {"fact": "event.merchant.country", "op": op, "value": val}
        if "category" in low or "sells" in low:
            return {"fact": "event.merchant.category", "op": op, "value": val}
        return {"fact": "event.merchant.id", "op": op, "value": val}
    if "biller" in low or "kind of bill" in low or "type of bill" in low or "bill category" in low:
        return {"fact": "event.biller_category", "op": op, "value": val}
    if "segment" in low or any(w in low for w in ("elderly", "student", "salaried", "business", "expat")):
        valid_segs = ("ELDERLY", "STUDENT", "SALARIED", "BUSINESS", "EXPAT_FAMILY", "GENERAL")
        if op in ("eq", "neq"):
            if not explicit_typed and val not in valid_segs:
                val = None
            if val is None:
                for seg in valid_segs:
                    if seg.lower().replace("_", " ") in low:
                        val = seg
                        break
        return {"fact": "event.customer.segment", "op": op, "value": val}
    if "age band" in low or "aged 60 or more" in low or "aged 60 or older" in low or any(b in low for b in ("18-25", "26-35", "36-45", "46-59", "60+")):
        if "aged 60 or more" in low or "aged 60 or older" in low:
            return {"fact": "event.customer.age_band", "op": "eq", "value": "60+"}
        valid_bands = ("18-25", "26-35", "36-45", "46-59", "60+")
        if op in ("eq", "neq"):
            if not explicit_typed and val not in valid_bands:
                val = None
            if val is None:
                for band in valid_bands:
                    if band in low:
                        val = band
                        break
        return {"fact": "event.customer.age_band", "op": op, "value": val}
    if "account was opened" in low or "account age" in low or ("open" in low and "days" in low):
        return {"fact": "event.customer.account_age_days", "op": op, "value": val}
    if "last active" in low or "last activity" in low:
        return {"fact": "event.customer.last_active_days", "op": op, "value": val}
    if ("home" in low or "usual" in low) and ("city" in low or "district" in low or "geo" in low):
        return {"fact": "event.customer.home_geo", "op": op, "value": val}
    if "beneficiary" in low or "saved payee" in low:
        if "bank" in low:
            return {"fact": "event.beneficiary.bank", "op": op, "value": val}
        if "name" in low:
            return {"fact": "event.beneficiary.name", "op": op, "value": val}
        return {"fact": "event.beneficiary.account_id", "op": op, "value": val}
    if "payee" in low:
        if "bank" in low:
            return {"fact": "event.counterparty.bank", "op": op, "value": val}
        if "name" in low:
            return {"fact": "event.counterparty.name", "op": op, "value": val}
        if "first paid" in low or "first seen" in low:
            return {"fact": "event.counterparty.first_seen", "op": op, "value": val}
        return {"fact": "event.counterparty.account_id", "op": op, "value": val}
    if "event type" in low or "this event is" in low or "the event is" in low:
        ev_map = {
            "mfs cash-out": "MFS_CASHOUT",
            "card payment": "CARD_TXN",
            "bill payment": "BILL_PAY",
            "incoming remittance": "REMITTANCE_IN",
            "salary credit": "SALARY_CREDIT",
            "device change": "DEVICE_CHANGE",
            "password reset": "PASSWORD_RESET",
            "beneficiary add": "BENEFICIARY_ADD",
            "sim swap": "SIM_SWAP",
            "analyst verdict": "ANALYST_VERDICT",
            "transfer": "TRANSFER",
            "login": "LOGIN",
        }
        if op in ("eq", "neq") and not explicit_typed and val not in ev_map.values():
            val = next((code for phrase, code in ev_map.items() if phrase in low), val)
        return {"fact": "event.type", "op": op, "value": val}
    if "source country" in low or ("remittance" in low and ("country" in low or "came from" in low)):
        return {"fact": "event.source_country", "op": op, "value": val}
    if "salary" in low and "who paid" in low:
        return {"fact": "event.source", "op": op, "value": val}
    if "login" in low and ("worked" in low or "succeeded" in low):
        if val is None and op == "eq":
            val = "false" not in low and "failed" not in low
        return {"fact": "event.success", "op": op, "value": val}
    if "old device" in low or "device before" in low:
        return {"fact": "event.old_device_id", "op": op, "value": val}
    if "new device" in low or "device after" in low:
        return {"fact": "event.new_device_id", "op": op, "value": val}
    if "device" in low:
        return {"fact": "event.device_id", "op": op, "value": val}
    if "card" in low:
        return {"fact": "event.card_id", "op": op, "value": val}
    if "agent" in low:
        return {"fact": "event.agent_id", "op": op, "value": val}
    if "verdict" in low:
        if op in ("eq", "neq") and not explicit_typed and val not in ("FRAUD", "LEGIT"):
            val = "FRAUD" if "fraud" in low else ("LEGIT" if "legit" in low else val)
        return {"fact": "event.verdict", "op": op, "value": val}
    if "ref_seq" in low or "earlier event the verdict" in low:
        return {"fact": "event.ref_seq", "op": op, "value": val}
    if "customer's own account" in low or "account at the bank" in low:
        return {"fact": "event.account_id", "op": op, "value": val}
    if "customer" in low and ("id" in low or "identifier" in low):
        return {"fact": "event.customer.id", "op": op, "value": val}
    if "geo" in low or "city" in low or "district" in low or "place" in low or "where this event was made" in low or "where the event was made" in low:
        return {"fact": "event.geo", "op": op, "value": val}

    # Unknown concept (Rule Language §1.6 item 5)
    slug = re.sub(r"[^a-z0-9]+", "_", low).strip("_")[:40] or "unmapped"
    return {"fact": f"unknown.{slug}", "op": op, "value": val}


def _parse_atom(clause: str, quotes: list[str]) -> dict[str, Any] | None:
    op, val, _ = _extract_op_and_value(clause, quotes)
    res = _infer_fact_and_refine(clause, op, val, quotes)
    if res is not None and res["op"] == "is_missing":
        res.pop("value", None)
    return res


def parse_condition_deterministic(text: str) -> dict[str, Any] | None:
    """Parse an English rule text's condition into a Rule Language AST deterministically."""
    masked, quotes = mask_quotes(text)
    cond_str = _strip_outcome_for_condition(masked)
    if not cond_str:
        return None
    return _parse_group_or_atom(cond_str, quotes)
