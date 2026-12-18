"""The words of every notification message. Pure functions, so tests can check them exactly.

Host, cluster, container, unit and mount names come from agents and are untrusted: they
are Discord-markdown-escaped before they go into a message, so a container named
"[click](https://evil.example)" or "**URGENT**" stays plain text. Mentions are blocked
separately (alerts.discord sends allowed_mentions: none).

Every builder returns an alerts.discord.Message: the whole text as before (a str), plus a
one-line headline for phone notifications, a title and the text of the box, and a tone
(how it went: the box's colour and Butter's face). The same escaped words go in every part.
"""

import re
from collections.abc import Iterable, Sequence

from alerts.discord import (
    DESCRIPTION_MAX,
    HEADS_UP,
    INFO,
    MAX_CONTENT_LENGTH,
    NEEDS_YOU,
    RESOLVED,
    TEST,
    TITLE_MAX,
    Message,
)

# Everything Discord treats as markdown: emphasis, code, strike, spoiler, quotes, headings,
# masked links, and the backslash itself.
# "<" too: Discord renders <@123>, <#123> and <:emoji:1> (no ping: mentions are blocked).
_MARKDOWN = re.compile(r"([\\*_`~|<>#\[\]()])")
# One line never takes the whole message: longer bodies are cut (with "…").
LINE_MAX = 300

EMOJI = {"red": "🔴", "yellow": "🟡", "info": "⚪"}
RESOLVED_EMOJI = "🟢"

OFFLINE_WORDS = {
    # rule ID: (went-away words, came-back words)
    "connectivity.offline": ("went offline", "is back online"),
    "k8s.cluster_offline": ("stopped reporting", "is reporting again"),
}

QUIET_TITLE = "🌙 While you were asleep"
SUMMARY_TITLE = "📋 Daily summary"
_TEST_TEXT = (
    "🧪 Test message from CronRack: alerts reach this channel. "
    "This is only a test; nothing is wrong."
)
TEST_MESSAGE = Message(
    _TEST_TEXT,
    headline=_TEST_TEXT,
    title="🧪 Test message",
    description="Alerts reach this channel. This is only a test; nothing is wrong.",
    tone=TEST,
)

# Tone -> the emoji of a headline that sums up several lines.
TONE_EMOJI = {
    NEEDS_YOU: EMOJI["red"],
    HEADS_UP: EMOJI["yellow"],
    INFO: EMOJI["info"],
    RESOLVED: RESOLVED_EMOJI,
}
# A line's emoji -> its tone. Worst first: the first tone any line has is the message's.
_TONE_OF_EMOJI = {emoji: tone for tone, emoji in TONE_EMOJI.items()}
_WORST_FIRST = (NEEDS_YOU, HEADS_UP, INFO, RESOLVED)


_WHITESPACE = re.compile(r"\s+")
# A zero-width space after ":" keeps Discord from turning agent text into a link.
_LINK = re.compile(r"://")
ZERO_WIDTH_SPACE = chr(0x200B)
_UNLINKED = ":" + ZERO_WIDTH_SPACE + "//"


def escape_markdown(value: str) -> str:
    """Plain text for Discord: markdown escaped, newlines and tabs collapsed to one space (so
    a name can't forge extra message lines), and no clickable links."""
    text = _WHITESPACE.sub(" ", str(value)).strip()
    text = _LINK.sub(_UNLINKED, text)
    return _MARKDOWN.sub(r"\\\1", text)


Line = tuple[str, str, str]  # (emoji, separator after the name, body)


def line(kind: str, rule_id: str, text: str, severity: str) -> Line:
    """One message line. kind: open | escalate | resolve."""
    body = escape_markdown(text)
    offline = OFFLINE_WORDS.get(rule_id)
    if kind == "resolve":
        if offline:
            return (RESOLVED_EMOJI, " ", offline[1])
        return (RESOLVED_EMOJI, ": ", f"Resolved: {body}")
    if offline:
        return (EMOJI.get(severity, "⚪"), " ", f"{offline[0]}: {body}")
    if kind == "escalate":
        return (EMOJI["red"], ": ", f"{body} (now red)")
    return (EMOJI.get(severity, "⚪"), ": ", body)


def discord_len(text: str) -> int:
    """Length as Discord counts it (UTF-16 code units): an emoji such as 🔴 counts 2.
    Counting characters instead could pass our check and still be refused by Discord."""
    return len(text.encode("utf-16-le")) // 2


def _fit(lines: list[str], limit: int = MAX_CONTENT_LENGTH) -> str:
    """Join lines; if that is too long for Discord, cut whole lines and say how many.
    Every line is at most LINE_MAX characters, so the first one always fits."""
    lines = [ln if len(ln) <= LINE_MAX else ln[: LINE_MAX - 1] + "…" for ln in lines]
    text = "\n".join(lines)
    if discord_len(text) <= limit:
        return text
    kept: list[str] = []
    for i, current in enumerate(lines):
        rest = len(lines) - i
        tail = f"…and {rest} more"
        if discord_len("\n".join([*kept, current, tail])) > limit:
            return "\n".join([*kept, f"…and {rest} more"])
        kept.append(current)
    return "\n".join(kept)


def _tone(lines: Sequence[Line]) -> str:
    """The worst line's tone, so Butter is never happy by mistake. line() gives an unknown
    severity the info emoji (INFO); a line not made by line(), or no line at all, counts as
    HEADS_UP."""
    tones = {_TONE_OF_EMOJI.get(emoji, HEADS_UP) for emoji, _sep, _body in lines}
    for tone in _WORST_FIRST:
        if tone in tones:
            return tone
    return HEADS_UP


def _changes(count: int) -> str:
    return "1 change" if count == 1 else f"{count} changes"


def _title(text: str) -> str:
    """At most TITLE_MAX as Discord counts it; never empty (Discord refuses an empty title)."""
    if not text:
        return "CronRack"
    if discord_len(text) <= TITLE_MAX:
        return text
    cut = text[: TITLE_MAX - 1]
    while discord_len(cut) > TITLE_MAX - 1:  # "…" takes the last unit
        cut = cut[:-1]
    return cut + "…"


def _block(name: str, lines: Sequence[Line]) -> list[str]:
    return [f"{name}:", *(f"{emoji} {body}" for emoji, _sep, body in lines)]


def subject_message(name: str, lines: Sequence[Line]) -> Message:
    """'🟡 nas: Disk / at 91%' for one line; 'nas:' and one line each for more.
    Box: title 'nas', one row per line; for several lines the headline is '🔴 nas: 2 changes'."""
    name = escape_markdown(name)
    tone = _tone(lines)
    rows = [f"{emoji} {body}" for emoji, _sep, body in lines]
    if len(lines) == 1:
        emoji, sep, body = lines[0]
        text = _fit([f"{emoji} {name}{sep}{body}"])
        headline = text
    else:
        text = _fit(_block(name, lines))
        headline = _fit([f"{TONE_EMOJI[tone]} {name}: {_changes(len(lines))}"])
    return Message(
        text,
        headline=headline,
        title=_title(name),
        description=_fit(rows, DESCRIPTION_MAX),
        tone=tone,
    )


def bundle_message(blocks: Iterable[tuple[str, Sequence[Line]]]) -> Message:
    """The one 'while you were asleep' message: every subject's held lines."""
    blocks = [(escape_markdown(name), lines) for name, lines in blocks]
    rows = [row for name, lines in blocks for row in _block(name, lines)]
    every_line = [ln for _name, lines in blocks for ln in lines]
    return Message(
        _fit([QUIET_TITLE, *rows]),
        headline=_fit([f"{QUIET_TITLE}: {_changes(len(every_line))}"]),
        title=QUIET_TITLE,
        description=_fit(rows, DESCRIPTION_MAX),
        tone=_tone(every_line),
    )


def summary_message(groups: Iterable[tuple[str, Sequence[tuple[str, str, bool]]]]) -> Message:
    """The daily summary: per group, '• name: text' (plus '(resolved)' for gone ones).
    Butter is happy only when everything in it has resolved."""
    out = [SUMMARY_TITLE]
    still_open = 0
    for group, items in groups:
        out.append(group)
        for name, text, resolved in items:
            suffix = " (resolved)" if resolved else ""
            still_open += not resolved
            out.append(f"• {escape_markdown(name)}: {escape_markdown(text)}{suffix}")
    status = f"{still_open} still open" if still_open else "nothing open"
    return Message(
        _fit(out),
        headline=_fit([f"{SUMMARY_TITLE}: {status}"]),
        title=SUMMARY_TITLE,
        description=_fit(out[1:], DESCRIPTION_MAX),
        tone=INFO if still_open else RESOLVED,
    )
