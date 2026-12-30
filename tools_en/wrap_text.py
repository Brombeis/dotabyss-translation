"""
Text-wrapping utils based on the character widths defined 
in data/font_metrics.json (generated via tools_en/extract_font_metrics.py)
"""

import json
import os
import re

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FONT_METRICS_PATH = os.path.join(REPO_ROOT, "data", "font_metrics.json")

MESSAGE_FONT_SIZE = 28
DOTMESSAGE_FONT_SIZE = 24

# Max total glyph width per line, in the same units as CHAR_WIDTHS.
# Calibrated in-game: a line of 44 uppercase M's fits without overflowing,
# so budget = 44 * M's width, minus a small safety margin for rounding.
MESSAGE_WIDTH_BUDGET = 1530

# The game only draws two rows; the third one is added by BrombeisAbyssMod
# (DialogueThirdLinePatch). Without it, the third line lands on top of the second.
# TODO: set to 3 once the AbyssMod release with that patch is out to players.
MAX_LINES = 2

# Overflow up to this much is within measurement/rounding slack.
OVERFLOW_TOLERANCE_PCT = 2

# useProportional renders spaces at nearly zero width; repeat them to compensate.
PROPORTIONAL_MODE = True
PROPORTIONAL_SPACE = " " * 1

# messageTextCenter and messageTextUnder are intentionally excluded due to not needing spaces
# duplicated due to their proportional text implementation being correct.
MESSAGE_COMMANDS = frozenset({"dotmessage", "message", "l2dmessage"})

with open(FONT_METRICS_PATH, "r", encoding="utf-8-sig") as _fh:
    _font_metrics = json.load(_fh)

CHAR_WIDTHS = dict(_font_metrics["widths"])
# Override space width since they're handled differently by the fontSpacing plugin
CHAR_WIDTHS[" "] = 0.4375 * CHAR_WIDTHS["M"]
_AVG_CHAR_WIDTH = sum(CHAR_WIDTHS.values()) / len(CHAR_WIDTHS)

OVERFLOW_WARNINGS = []

# The "<br> " every finished value ends with. Stripped before re-wrapping so
# running the wrapper over its own output is a no-op instead of measuring the
# tag's characters as if they were glyphs.
_TRAILING_BR = re.compile(r"<br>\s*$", re.IGNORECASE)
BR_RE = re.compile(r"<br>", re.IGNORECASE)


def normalize(text):
    """Substitutions that apply to every value, wrapped or not.

    The player placeholder is normalised *to* <user>, the reverse of what the
    assetbundle pipeline this code came from did. %user% is the message-log
    form: TranslationPatch.cs converts <user> → %user% on the way into the log
    and back again for lookup. The novel path hands values straight to the
    game's own NovelText.Parse, which resolves <user> — the same form the raw
    script and every JSON key already use.
    """
    text = text.replace("%user%", "<user>")
    return re.sub(r"…+", "...", text)


def strip_trailing_br(text):
    return _TRAILING_BR.sub("", text)


def format_dotmessage_text(en):
    """Size-tag a dotmessage text field without adding line breaks."""
    if re.search(r"<size=", en, re.IGNORECASE):
        return en
    return f"<size={DOTMESSAGE_FONT_SIZE}>{en}"


def format_message_text(en, context=""):
    """Wrap and size-tag a message text field.

    Passes through unchanged if already tagged. If the translation is already
    broken into at most MAX_LINES lines that all fit within the budget, the
    manual split is respected. Otherwise the text is re-wrapped.
    """
    if re.search(r"<size=", en, re.IGNORECASE):
        return en

    # A doubled <br> would otherwise waste one of the available rows.
    lines = [line for line in BR_RE.split(en) if line.strip()] or [""]
    if len(lines) > MAX_LINES or any(display_width(line) > MESSAGE_WIDTH_BUDGET for line in lines):
        lines = _wrap_lines(" ".join(lines))

    # Every line but the last is guaranteed to fit; the last gets whatever is
    # left over, so it's the one that can silently overflow when the translation
    # is too long or has an unbreakable word.
    over_pct = _overflow_pct(lines[-1])
    if over_pct > OVERFLOW_TOLERANCE_PCT:
        OVERFLOW_WARNINGS.append(
            f"  [{context}] line {len(lines)} overflows by {over_pct:.0f}%: {lines[-1]!r}"
        )

    if PROPORTIONAL_MODE:
        return "<br>".join(_expand_spaces(line) for line in lines) + "<br> "

    size_tag = f"<size={MESSAGE_FONT_SIZE}>"
    padded = [pad_to(line, MESSAGE_WIDTH_BUDGET) for line in lines[:-1]]
    return "<br>".join(size_tag + line for line in padded + lines[-1:]) + "<br> "


def _wrap_lines(text):
    """Greedily break text into as few lines as possible, at most MAX_LINES."""
    lines = []
    rest = text
    while rest:
        # From the second line on, a line within the tolerance is left alone
        # rather than pushing a single word onto a line of its own.
        if len(lines) == MAX_LINES - 1 or (lines and _overflow_pct(rest) <= OVERFLOW_TOLERANCE_PCT):
            lines.append(rest)
            break
        line, rest = word_wrap_at(rest, MESSAGE_WIDTH_BUDGET)
        lines.append(line)
    return lines


def _overflow_pct(line):
    return (display_width(line) / MESSAGE_WIDTH_BUDGET - 1) * 100


def _expand_spaces(text):
    """Replace each space with PROPORTIONAL_SPACE, preserving tags and markup."""
    return text.replace(" ", PROPORTIONAL_SPACE)


def _tokenize_wrappable(text):
    """Split text into chunks at each literal space and after each fullwidth
    comma. Concatenating the returned chunks reproduces text exactly."""
    tokens = []
    current = ""
    for ch in text:
        current += ch
        if ch == " " or ch == "，":
            tokens.append(current)
            current = ""
    if current:
        tokens.append(current)
    return tokens


def word_wrap_at(text, width_budget):
    """Split text at the last word boundary within width_budget display width."""
    if display_width(text) <= width_budget:
        return text, ""

    tokens = _tokenize_wrappable(text)
    current = ""
    last_good_split = 0

    for i, tok in enumerate(tokens):
        candidate = current + tok
        # A token carries its own trailing space (see _tokenize_wrappable).
        # If this token ends the line, that space is dropped at the <br>, so
        # it must not count against the budget when fit-checking.
        if display_width(candidate.rstrip(" ")) <= width_budget:
            current = candidate
            last_good_split = i + 1
        else:
            break

    if last_good_split == 0:
        # First word already too long; hard-split at width_budget.
        pos = 0
        dlen = 0.0
        while pos < len(text):
            dlen += char_width(text[pos])
            pos += 1
            if dlen >= width_budget:
                break
        return text[:pos], text[pos:].lstrip()

    return current.rstrip(" "), "".join(tokens[last_good_split:])


def pad_to(text, target_width):
    current = display_width(text)
    space_w = char_width(" ")
    while current < target_width:
        text += " "
        current += space_w
    return text


def char_width(ch):
    return CHAR_WIDTHS.get(ch, _AVG_CHAR_WIDTH)


def display_width(text):
    """Sum of glyph advance widths for wrap purposes."""
    return sum(char_width(ch) for ch in text)
