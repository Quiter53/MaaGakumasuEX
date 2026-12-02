"""Resolve complete OCR titles against card families, preserving visible '+'."""
import unicodedata
from difflib import SequenceMatcher


def kana_key(text):
    return ''.join(chr(ord(c) + 0x60) if '\u3041' <= c <= '\u3096' else c for c in text)


def title_key(text):
    text = kana_key(unicodedata.normalize('NFKC', text).casefold())
    # A heart distinguishes e.g. 微熱ノスタルジー from 微熱ノスタルジー♡.
    return ''.join(c for c in text if c.isalnum() or c in '+♡♥')


def canonical_card_title(observed, names):
    query = title_key(observed)
    base = query.rstrip('+')
    suffix = query[len(base):]
    if not base or '+' in base:
        return None
    families = {}
    for name in names:
        family = unicodedata.normalize('NFKC', name).rstrip('+')
        families.setdefault(title_key(family), set()).add(family)
    if base in families:
        choices = families[base]
        return next(iter(choices)) + suffix if len(choices) == 1 else None
    ranked = sorted((SequenceMatcher(None, base, key, autojunk=False).ratio(), key)
                    for key in families if min(len(base), len(key)) > 3)
    if not ranked:
        return None
    score, key = ranked[-1]
    runner_up = ranked[-2][0] if len(ranked) > 1 else 0
    if score < .8 or score - runner_up < .1 or len(families[key]) != 1:
        return None
    return next(iter(families[key])) + suffix
