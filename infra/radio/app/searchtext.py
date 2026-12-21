from __future__ import annotations

import re
from difflib import SequenceMatcher

from .geocode import normalise

try:
    from rapidfuzz import fuzz as _rapid_fuzz
except Exception:
    _rapid_fuzz = None

DIGIT_WORDS = {
    "khong": 0,
    "mot": 1,
    "hai": 2,
    "ba": 3,
    "bon": 4,
    "tu": 4,
    "nam": 5,
    "lam": 5,
    "sau": 6,
    "bay": 7,
    "tam": 8,
    "chin": 9,
}
NUMBER_WORDS = set(DIGIT_WORDS) | {"muoi", "linh", "le", "tram", "nghin"}

WORD_DIGITS = {
    0: "khong",
    1: "mot",
    2: "hai",
    3: "ba",
    4: "bon",
    5: "nam",
    6: "sau",
    7: "bay",
    8: "tam",
    9: "chin",
}

NUMERIC_CONTEXT = {
    "quoc",
    "lo",
    "tinh",
    "huyen",
    "hem",
    "kiet",
    "so",
    "thang",
    "ngay",
    "khu",
    "pho",
    "phuong",
    "quan",
    "xa",
    "ap",
    "nha",
    "duong",
    "dai",
    "ngo",
    "ngach",
    "to",
    "nhom",
    "tuyen",
    "cau",
    "ong",
    "ba",
}

ABBREVIATIONS = {
    "ql": "quoc lo",
    "tl": "tinh lo",
    "hl": "huyen lo",
    "tp": "thanh pho",
    "tx": "thi xa",
    "tt": "thi tran",
    "kp": "khu pho",
    "p": "phuong",
    "q": "quan",
    "h": "huyen",
    "x": "xa",
    "d": "duong",
}

ATTACHED_ABBREVIATIONS = {
    "ql": "quoc lo",
    "tl": "tinh lo",
    "hl": "huyen lo",
    "p": "phuong",
    "q": "quan",
    "h": "huyen",
    "x": "xa",
}

PHONETIC_PATTERNS = (
    (re.compile(r"ngh"), "n"),
    (re.compile(r"ng"), "n"),
    (re.compile(r"ph"), "f"),
    (re.compile(r"tr|ch"), "c"),
    (re.compile(r"s"), "x"),
    (re.compile(r"r"), "g"),
    (re.compile(r"c|k|q"), "k"),
)


def _parse_number(words: list[str]) -> int | None:
    total = 0
    current = 0
    seen = False
    after_tens = False
    for word in words:
        if word in DIGIT_WORDS:
            digit = DIGIT_WORDS[word]
            if not seen:
                current = digit
                seen = True
            elif after_tens:
                current += digit
                after_tens = False
            elif current == 0:
                current = digit
            else:
                current = current * 10 + digit
            continue
        if word == "muoi":
            current = (current if seen else 1) * 10
            seen = True
            after_tens = True
            continue
        if word in {"linh", "le"}:
            after_tens = True
            continue
        if word == "tram":
            total += (current if seen else 1) * 100
            current = 0
            seen = False
            after_tens = False
            continue
        if word == "nghin":
            total = (total + (current if seen else 1)) * 1000
            current = 0
            seen = False
            after_tens = False
            continue
        return None
    if not seen and current == 0 and total == 0:
        return None
    return total + current


def _numeric_tokens(tokens: list[str]) -> list[str]:
    result: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        attached_word = re.fullmatch(
            r"(khong|mot|hai|ba|bon|tu|nam|lam|sau|bay|tam|chin)(\d+[a-z]?)",
            token,
        )
        if attached_word:
            prefix = DIGIT_WORDS[attached_word.group(1)]
            suffix = attached_word.group(2)
            result.append(f"{prefix}{suffix}")
            index += 1
            continue
        if token in DIGIT_WORDS:
            end = index
            while end < len(tokens) and tokens[end] in NUMBER_WORDS:
                end += 1
            run = tokens[index:end]
            context_before = tokens[index - 1] if index > 0 else ""
            context_after = tokens[end] if end < len(tokens) else ""
            numeric_context = (
                len(run) > 1
                or context_before in NUMERIC_CONTEXT
                or context_after in NUMERIC_CONTEXT
            )
            value = _parse_number(run) if numeric_context else None
            if value is not None:
                suffix = ""
                if (
                    end < len(tokens)
                    and len(tokens[end]) == 1
                    and tokens[end].isalpha()
                ):
                    suffix = tokens[end]
                    end += 1
                result.append(f"{value}{suffix}")
                index = end
                continue
        result.append(token)
        index += 1
    return result


def number_to_digits(text: str) -> str:
    normalized = normalise(text)
    if not normalized:
        return ""
    return " ".join(_numeric_tokens(normalized.split()))


def _int_words(value: int) -> str:
    if 0 <= value <= 9:
        return WORD_DIGITS[value]
    if 10 <= value <= 99:
        tens = value // 10
        units = value % 10
        if tens == 1:
            prefix = "muoi"
        else:
            prefix = f"{WORD_DIGITS[tens]} muoi"
        if units:
            return f"{prefix} {WORD_DIGITS[units]}"
        return prefix
    return " ".join(WORD_DIGITS[int(char)] for char in str(value))


def digits_to_words(text: str) -> str:
    normalized = normalise(text)
    if not normalized:
        return ""
    result = []
    for token in normalized.split():
        if token.isdigit():
            result.extend(_int_words(int(token)).split())
            continue
        match = re.fullmatch(r"(\d+)([a-z])", token)
        if match:
            result.extend(_int_words(int(match.group(1))).split())
            result.append(match.group(2))
            continue
        result.append(token)
    return " ".join(result)


def _expand_normalized(text: str) -> str:
    tokens = text.split()
    result: list[str] = []
    for token in tokens:
        if token in ABBREVIATIONS:
            result.extend(ABBREVIATIONS[token].split())
            continue
        attached = re.fullmatch(r"(ql|tl|hl|p|q|h|x)(\d+[a-z]?)", token)
        if attached:
            result.extend(ATTACHED_ABBREVIATIONS[attached.group(1)].split())
            result.append(attached.group(2))
            continue
        result.append(token)
    return " ".join(result)


def expand_abbreviations(text: str) -> str:
    normalized = normalise(text)
    if not normalized:
        return ""
    return _expand_normalized(normalized)


def phonetic_key(text: str) -> str:
    value = normalise(text)
    if not value:
        return ""
    for pattern, replacement in PHONETIC_PATTERNS:
        value = pattern.sub(replacement, value)
    return " ".join(value.split())


def similarity(left: str, right: str) -> float:
    first = normalise(left)
    second = normalise(right)
    if not first or not second:
        return 0.0
    if first == second:
        return 100.0
    if _rapid_fuzz is not None:
        return (
            0.7 * float(_rapid_fuzz.WRatio(first, second))
            + 0.3 * float(_rapid_fuzz.ratio(first, second))
        )
    direct = SequenceMatcher(None, first, second).ratio() * 100.0
    sorted_first = " ".join(sorted(first.split()))
    sorted_second = " ".join(sorted(second.split()))
    ordered = SequenceMatcher(None, sorted_first, sorted_second).ratio() * 100.0
    return max(direct, ordered)


def fuzzy_similarity(left: str, right: str) -> float:
    first = normalise(left)
    second = normalise(right)
    if not first or not second:
        return 0.0
    score = similarity(first, second)
    first_tokens = set(first.split())
    second_tokens = set(second.split())
    if first_tokens and first_tokens <= second_tokens:
        extra = len(second_tokens - first_tokens)
        partial = (
            float(_rapid_fuzz.WRatio(first, second))
            if _rapid_fuzz is not None
            else SequenceMatcher(None, first, second).ratio() * 100.0
        )
        score = max(score, min(100.0, partial - 2.0 * extra))
    return score


def search_variants(text: str) -> tuple[str, ...]:
    original = normalise(text)
    if not original:
        return ()
    expanded = _expand_normalized(original)
    original_numeric = " ".join(_numeric_tokens(original.split()))
    expanded_numeric = " ".join(_numeric_tokens(expanded.split()))
    values = [
        original,
        expanded,
        original_numeric,
        expanded_numeric,
        digits_to_words(original),
    ]
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        cleaned = " ".join((value or "").split())
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return tuple(result)
