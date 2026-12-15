"""Spot personal data (ID numbers, card and bank numbers, scans of documents) before it is sent
to a cloud model, so the user can stop it. Keys and passwords are handled separately: they are
always redacted (safety.redact)."""
from __future__ import annotations

import re

# --- Numbers with a recognisable shape -----------------------------------------------------------

_SSN = re.compile(r"(?<![\d-])(?!000|666|9\d\d)(\d{3})([- ])(?!00)(\d{2})\2(?!0000)(\d{4})(?![\d-])")
_SEP = r"(?:\s*(?:is|was|are|=|:|#)\s*|[\s:#.\-]{1,6})(?:(?:no|number)[.:]?\s*)?"
_SSN_LABELLED = re.compile(
    r"(?i)\b(ssn|ss#|social[\s-]*security(?:[\s-]*(?:number|no\.?|#))?)\b" + _SEP +
    r"(\d{3}[- ]?\d{2}[- ]?\d{4})(?!\d)")
_CARD = re.compile(r"(?<![\d-])([3-6]\d{3}(?:[ -]?\d){9,15})(?![\d-])")
_IBAN = re.compile(r"\b([A-Z]{2}\d{2}(?: ?[A-Z0-9]){11,30})\b")

# --- Values that are only recognisable by their label --------------------------------------------

_LABELLED = [
    ("passport number", r"passport(?:\s*(?:number|no\.?|#))?"),
    ("driver's licence number", r"driver'?s?\s*licen[cs]e(?:\s*(?:number|no\.?|#))?|\bDL\s*#"),
    ("bank routing number", r"routing(?:\s*(?:number|no\.?|#))|\bABA\b"),
    ("bank account number", r"(?:bank\s*)?account\s*(?:number|no\.?|#)|\bacct\.?\s*(?:no\.?|#)"),
    ("tax ID", r"\b(?:EIN|ITIN|TIN)\b|tax\s*(?:payer\s*)?id(?:entification)?(?:\s*number)?"),
    ("date of birth", r"date\s*of\s*birth|\bDOB\b|\bbirth\s*date"),
]
_LABELLED_RE = [(kind, re.compile(r"(?i)(?:" + label + r")" + _SEP + r"([A-Z0-9](?:[A-Z0-9\-/.]|\s(?=\d)){3,24})"))
                for kind, label in _LABELLED]

# --- Files and commands -------------------------------------------------------------------------

_SENSITIVE_NAME = re.compile(
    r"(?i)(?<![a-z])(ssn|social[-_ ]?security|passport|driver'?s?[-_ ]?licen[cs]e|licen[cs]e[-_ ]?card"
    r"|id[-_ ]?card|national[-_ ]?id|green[-_ ]?card|birth[-_ ]?cert(ificate)?|w-?2|w-?9|1099|1040"
    r"|tax[-_ ]?return|bank[-_ ]?statement|pay[-_ ]?stub|payslip|medical|health[-_ ]?record"
    r"|insurance[-_ ]?card|credit[-_ ]?card)(?![a-z])")
_PICTURE_READERS = re.compile(r"(?<![\w.-])(tesseract|ocrmypdf|zbarimg|gocr|cuneiform)(?![\w-])")
_ENCODED = re.compile(r"(?:data:[\w/+.-]+;base64,)?[A-Za-z0-9+/]{800,}={0,2}")


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _iban_ok(raw: str) -> bool:
    s = raw.replace(" ", "")
    if not 15 <= len(s) <= 34:
        return False
    s = s[4:] + s[:4]
    try:
        return int("".join(str(int(c, 36)) for c in s)) % 97 == 1
    except ValueError:
        return False


def mask(value: str) -> str:
    """Show only the last few characters, so the warning itself doesn't spread the data."""
    v = re.sub(r"[\s-]", "", value)
    keep = 4 if len(v) > 6 else 2
    return "•" * max(3, len(v) - keep) + v[-keep:]


def scan_text(text: str) -> list[dict]:
    """Personal data found in text: [{"kind", "masked"}], at most one entry per value."""
    found: list[dict] = []
    seen: set = set()

    def add(kind: str, value: str):
        key = (kind, re.sub(r"\D", "", value) or value)
        if key not in seen:
            seen.add(key)
            found.append({"kind": kind, "masked": mask(value)})

    for m in _SSN.finditer(text):
        add("Social Security number", m.group(0))
    for m in _SSN_LABELLED.finditer(text):
        add("Social Security number", m.group(2))
    for m in _CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group(1))
        if 13 <= len(digits) <= 19 and len(set(digits)) > 1 and _luhn(digits):
            add("payment card number", m.group(1))
    for m in _IBAN.finditer(text):
        if _iban_ok(m.group(1)):
            add("bank account (IBAN)", m.group(1))
    for kind, rx in _LABELLED_RE:
        for m in rx.finditer(text):
            value = m.group(1).strip(" .-/")
            if sum(c.isdigit() for c in value) >= 4:
                add(kind, value)
    if _ENCODED.search(text):
        found.append({"kind": "encoded file data (could be a picture or document)",
                      "masked": f"{len(max(_ENCODED.findall(text), key=len))} characters"})
    return found[:20]


def scan_call(name: str, args: dict) -> list[dict]:
    """Warnings about where a tool result came from: a file that sounds like an ID document, or
    text read out of a picture."""
    target = str(args.get("command") or args.get("path") or "")
    found = []
    m = _SENSITIVE_NAME.search(target)
    if m:
        found.append({"kind": f"content of a file whose name suggests personal documents ({m.group(0)})",
                      "masked": target[:120]})
    if name == "run_command" and _PICTURE_READERS.search(target):
        found.append({"kind": "text read out of a picture or scan", "masked": target[:120]})
    return found
