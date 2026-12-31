"""Keep only the text a person reading the mail would see.

Forwarded mail (bills, notices, customer mail) is written by someone else and
may hide instructions meant for the agent: white or tiny text, display:none
blocks, zero-width characters, or a text/plain part that differs from the HTML
everyone looks at. This module drops what a reader can't see and splits off the
forwarded part so the agent treats it as data.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, replace
from html.parser import HTMLParser

# Zero-width, bidi-control, soft hyphen and Unicode "tag" characters: invisible
# on screen, but a model reads them.
INVISIBLE_CHARS = re.compile(
    "[\u00ad\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\U000e0000-\U000e007f]"
)

_SKIP_TAGS = {"script", "style", "head", "title", "template", "noscript", "svg", "object", "iframe"}
# Never shown, but in every ordinary mail: no reason to warn the owner about hidden text.
_FURNITURE = {"script", "style", "title"}
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_BOXES = {"html", "body", "center", "div", "td", "th", "li"}  # what a <div> in them may stay open in
_BLOCK_TAGS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "blockquote", "hr"}

_WHITE = r"(?:white|#fff(?:fff)?\b|rgba?\(\s*255\s*,\s*255\s*,\s*255\s*(?:,\s*[\d.]+\s*)?\))"
_NO_SIZE = re.compile(
    r"(?<![\w-])(?:max-)?(?:height|width)\s*:\s*0+(?:\.0+)?(?:\s*(?:px|pt|em|rem|%))?\s*(?:;|!|$)"
)
_HIDDEN_STYLE = [
    re.compile(r"display\s*:\s*none"),
    re.compile(r"visibility\s*:\s*(?:hidden|collapse)"),
    _NO_SIZE,
    re.compile(r"(?<![\w-])color\s*:\s*transparent"),
    re.compile(r"(?:left|top|text-indent|margin-left)\s*:\s*-\d{3,}"),
    re.compile(r"clip\s*:\s*rect\(\s*0"),
    re.compile(r"clip-path\s*:\s*(?:inset\(\s*(?:100%|50%\s*\))|circle\(\s*0(?:px|%)?\s*(?:\)|at))"),
    re.compile(r"clip-path\s*:\s*polygon\([0\s,px%]+\)"),
]
_TEXT_COLOUR = re.compile(r"(?<![\w-])color\s*:\s*([^;]+)")
# background-clip:text paints only behind the letters, so its "text" counts as a background that is not dark.
_BACKGROUND = re.compile(
    r"(?:(?<![\w-])background(?:-color|-image)?|background-clip(?=\s*:\s*text))\s*:\s*([^;]+)"
)
_NOT_CSS = re.compile(r"/\*.*?(?:\*/|\Z)|\"[^\"\n]*\"?|'[^'\n]*'?", re.DOTALL)  # comments and strings
# `b\61 ckground` is a background. Not \5b8b and the like: Chinese font names are written so.
_ESCAPE = re.compile(r"\\(?![1-9a-f][0-9a-f]{3})")
# Font sizes at or below these are unreadable. Other units are about a letter or 1% of the window: 0.5.
_TINY_FONT = {"px": 4.0, "pt": 3.0, "em": 0.3, "rem": 0.3, "%": 30.0}
_TINY_FONT |= {"mm": 1.0, "cm": 0.1, "in": 0.04, "pc": 0.25, "q": 4.0}


def _hidden_by_style(style: str) -> bool:
    """Hidden, going by this style alone."""
    s = style.lower()
    return _always_hidden(s) or _tiny_font(s) is True or any(map(_is_white, _TEXT_COLOUR.findall(s)))


def _always_hidden(s: str) -> bool:
    """Hidden in a way that nothing inside the element can undo."""
    if any(p.search(s) for p in _HIDDEN_STYLE):
        return True
    m = re.search(r"(?<![\w-])opacity\s*:\s*([\d.]+)", s)
    return bool(m and _num(m.group(1)) <= 0.1)


def _tiny_font(s: str) -> bool | None:
    """True: unreadable. False: readable whatever is around it. None: depends on what is around it."""
    sizes = re.findall(r"(?<![\w-])font-size\s*:\s*([\d.]+(?:e[+-]?\d+)?)\s*([a-z]+|%)?", s)
    if any(_num(n) <= _TINY_FONT.get(unit or "px", 0.5) for n, unit in sizes):
        return True
    return False if sizes and all(unit in ("px", "pt") for _, unit in sizes) else None


def _is_white(colour: str) -> bool:
    return bool(re.match(_WHITE, colour.strip()))


def _is_dark(colour: str) -> bool:
    """White text can be read on it. False for anything but a plain colour."""
    c = re.sub(r"!\s*important$", "", colour.strip()).strip()  # any other "!" makes a browser ignore it
    c = {"black": "#000000"}.get(c, c)
    if m := re.fullmatch(r"#([0-9a-f]{3}|[0-9a-f]{6})", c):
        digits = m.group(1) if len(m.group(1)) == 6 else "".join(ch * 2 for ch in m.group(1))
        rgb = [int(digits[k : k + 2], 16) for k in (0, 2, 4)]
    elif m := re.fullmatch(r"rgb\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)", c):
        rgb = [int(g) for g in m.groups()]
    else:
        return False
    red, green, blue = ((v / 255) ** 2.2 for v in rgb)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue < 0.45  # a contrast with white of 2 or more


def _num(raw: str) -> float:
    try:
        return float(raw)
    except ValueError:
        return 1.0


# Rules for phones or for printing do not hide anything from the owner's screen.
_OTHER_MEDIA = re.compile(
    r"@media\s+(?:print|(?:only\s+)?(?:screen\s+and\s+)?\(\s*max-(?:device-)?width\s*:\s*[1-7]?\d?\dpx\s*\))"
    r"\s*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}",
    re.IGNORECASE,
)


def _styled_part(selector: str) -> str:
    """`.bill .note` hides the note, not the bill. The whole selector if that is not clear."""
    last = re.split(r"[\s>+~]+", selector.strip())[-1]
    return last if re.fullmatch(r"[\w-]*(?:[.#][\w-]+)+", last) else selector


def _hidden_selectors(html: str) -> tuple[set[str], set[str]]:
    """Classes and ids that a <style> block hides (simple `.name` / `#name` rules)."""
    classes: set[str] = set()
    ids: set[str] = set()
    # These patterns never scan the same text twice: a mail that takes minutes to read would
    # still be unread after a restart, and stop the secretary again.
    for css in re.findall(r"<style\b[^<>]*>(.*?)(?:</style>|\Z)", html, flags=re.DOTALL | re.IGNORECASE):
        css = _OTHER_MEDIA.sub("", css)
        css = css[: css.rfind("}") + 1]  # after the line above, which can take the last "}" away
        for selectors, decl in re.findall(r"(?<![^{}])([^{}]+)\{([^}]*)\}", css):
            if not _hidden_by_style(decl):
                continue
            for selector in map(_styled_part, selectors.split(",")):
                classes.update(re.findall(r"\.([\w-]+)", selector))
                ids.update(re.findall(r"#([\w-]+)", selector))
    return classes, ids


def _hidden_element(
    tag: str, attrs: dict[str, str | None], hidden_classes: set[str], hidden_ids: set[str]
) -> bool:
    if tag in _SKIP_TAGS or "hidden" in attrs:
        return True
    if hidden_classes & set((attrs.get("class") or "").split()) or (attrs.get("id") or "") in hidden_ids:
        return True
    return (attrs.get("aria-hidden") or "").lower() == "true" and tag != "img"


@dataclass(frozen=True)
class _Look:
    """How text looks here, from every element open around it."""

    hidden: bool = False
    tiny: bool = False
    white: bool = False
    dark: bool = False  # on a background that is known to be dark (a <style> rule's is not looked at)
    same: bool = False  # in the colour of its background; what is inside may have another by a rule

    @property
    def hides(self) -> bool:
        return self.hidden or self.tiny or (self.white and not self.dark)

    def inside(self, tag: str, attrs: dict[str, str | None], hidden: bool, style: str) -> _Look:
        tiny = _tiny_font(style)
        colours = _TEXT_COLOUR.findall(style) or ([(attrs.get("color") or "").lower()] if tag == "font" else [])
        bgcolor = (attrs.get("bgcolor") or "").lower() if tag in ("body", "table", "tr", "td", "th") else ""
        backgrounds = _BACKGROUND.findall(style) or [bgcolor]
        dark = all(map(_is_dark, backgrounds)) if any(backgrounds) else self.dark
        return replace(
            self,
            hidden=self.hidden or hidden or _always_hidden(style),
            tiny=self.tiny if tiny is None else tiny,
            white=any(map(_is_white, colours)) or (self.white and not any(map(_is_dark, colours))),
            dark=dark and not _ESCAPE.search(style),
            same=any(map(_is_dark, colours)) and len({c.strip() for c in [*colours, *backgrounds]}) == 1,
        )


class _VisibleText(HTMLParser):
    def __init__(self, hidden_classes: set[str], hidden_ids: set[str]) -> None:
        super().__init__(convert_charrefs=True)
        self.hidden_classes = hidden_classes
        self.hidden_ids = hidden_ids
        self.all_closed = False  # no end tag of a cell, list item or link is left out
        self.out: list[str] = []
        # Two looks each: by the style as written, and without its comments and strings.
        self.stack: list[tuple[str, list[_Look]]] = []
        self.open_tags: Counter[str] = Counter()
        self.hidden_chars = 0

    @property
    def looks(self) -> list[_Look]:
        return self.stack[-1][1] if self.stack else [_Look(), _Look()]

    @property
    def hiding(self) -> bool:
        written, bare = self.looks
        return written.hides or bare.hides or (written.same and bare.same)

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): v for k, v in reversed(attrs)}  # of two style attributes, browsers use the first
        if tag in _BLOCK_TAGS and not self.hiding:
            self.out.append("\n")
        if tag in _VOID_TAGS:
            return
        hidden = _hidden_element(tag, a, self.hidden_classes, self.hidden_ids)
        style = (a.get("style") or "").lower()
        styles = style, _NOT_CSS.sub("", style)
        self.stack.append((tag, [look.inside(tag, a, hidden, s) for look, s in zip(self.looks, styles)]))
        self.open_tags[tag] += 1

    def handle_startendtag(self, tag, attrs):
        # Browsers skip this "/" in HTML: <div style="display:none"/> hides what follows.
        # Real text matters more, so not where it may show: after a zero height (it sticks out), a size
        # or colour (it may be set again), or where a later tag can close this one, as <p> does in a <p>.
        a = dict(attrs)
        style = _NO_SIZE.sub("", (a.get("style") or "").lower())
        stays = self.all_closed and tag in ("div", "span") and (not self.stack or self.stack[-1][0] in _BOXES)
        if stays and ("hidden" in a or _always_hidden(style)):
            self.handle_starttag(tag, [("hidden", "")])
        elif tag in _BLOCK_TAGS and not self.hiding:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in _BLOCK_TAGS and not self.hiding:
            self.out.append("\n")
        while self.open_tags[tag]:
            closed, _ = self.stack.pop()
            self.open_tags[closed] -= 1
            if closed == tag:
                return

    def handle_data(self, data):
        if self.hiding:
            if self.stack[-1][0] not in _FURNITURE:
                self.hidden_chars += len(data.strip())
        else:
            self.out.append(data)


@dataclass
class CleanText:
    text: str
    hidden_removed: bool  # something invisible to a reader was dropped


def _tidy(text: str) -> str:
    lines = [re.sub(r"[ \t ]+", " ", ln).strip() for ln in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def strip_invisible_chars(text: str) -> tuple[str, bool]:
    cleaned = INVISIBLE_CHARS.sub("", text)
    return cleaned, cleaned != text


_COMMENT = re.compile(r"<!--(?:-?>|.*?--!?>|(.*))", re.DOTALL)  # ends where it does in a browser


def visible_html_text(html: str) -> CleanText:
    parser = _VisibleText(*_hidden_selectors(html))

    def drop(m: re.Match[str]) -> str:
        # An unclosed comment takes the rest of the mail with it: say so.
        parser.hidden_chars += len((m[1] or "").strip())
        return ""

    html = _COMMENT.sub(drop, html)
    ends = re.findall(r"<(/?)(?:t[dhr]|li|d[dt]|a|button)\b", html, re.IGNORECASE)
    parser.all_closed = ends.count("") == ends.count("/")
    parser.feed(html)
    parser.close()
    text, had_chars = strip_invisible_chars("".join(parser.out))
    return CleanText(_tidy(text), parser.hidden_chars > 0 or had_chars)


def plain_text(text: str) -> CleanText:
    cleaned, had_chars = strip_invisible_chars(text)
    return CleanText(_tidy(cleaned), had_chars)


# Where a forwarded message starts (Gmail, Outlook, Apple Mail; zh-TW and English).
_FORWARD_MARKERS = re.compile(
    r"^\s*(?:"
    r"-{2,}\s*(?:Forwarded message|轉寄的郵件|轉寄郵件|原始郵件|Original Message)\s*-{2,}"
    r"|Begin forwarded message:"
    r"|開始轉寄的郵件："
    r"|_{10,}"
    r")\s*$",
    re.IGNORECASE | re.MULTILINE,
)


def split_forwarded(text: str) -> tuple[str, str]:
    """(the owner's own words, the forwarded part) — the second is '' if none."""
    m = _FORWARD_MARKERS.search(text)
    if not m:
        return text, ""
    return text[: m.start()].strip(), text[m.start() :].strip()


# Tags the agent's prompt is built from; text must not be able to close or fake them.
_PROMPT_TAGS = re.compile(r"<\s*(/?)\s*(events?|forwarded|owner_message|memory|system)\b", re.IGNORECASE)


def neutralize_tags(text: str) -> str:
    return _PROMPT_TAGS.sub(lambda m: f"‹{m.group(1)}{m.group(2)}", text)
