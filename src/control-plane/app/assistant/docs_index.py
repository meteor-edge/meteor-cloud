"""Keyword search (BM25) over the product docs, for "how do I…?" questions.

The corpus is ``docs/**/*.md`` and ``contracts/*.md``: next to the source tree in a
checkout, at ``/docs`` and ``/contracts`` in the image (see the Dockerfile). It is read
once per process and kept in memory; there is no database and nothing to re-index.
"""

from __future__ import annotations

import html
import logging
import math
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)

# The console renders docs/ at /docs; contracts are linked where the docs link them.
CONTRACTS_URL = "https://github.com/meteor-edge/meteor-cloud/blob/master/"
MAX_SECTION_CHARS = 1500

_K1, _B = 1.2, 0.75
_HEADING_WEIGHT, _TITLE_WEIGHT = 3, 2

_WORD_RE = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*")
_HEADING_RE = re.compile(r"(#{1,6})\s+(.+?)\s*#*\s*$")
_STOPWORDS = frozenset(
    "a am an and any are as at be been by can ca could did do does for from get has have how i if in into is "
    "it its me my not of on or our should that the their then there these this to us use want was we what when "
    "where which who why will with would you your".split()
)
# Users say one, the docs say the other.
_SYNONYMS = {
    "connect": ("register", "enroll"),
    "onboard": ("register", "enroll"),
    "pair": ("register", "enroll"),
    "alarm": ("alert", "rule"),
    "notification": ("alert", "webhook"),
    "notified": ("alert", "webhook"),
    "restart": ("reboot",),
    "undo": ("rollback",),
    "revert": ("rollback",),
    "invite": ("member",),
    "user": ("member",),
    "ssh": ("terminal", "shell"),
}
# Pages for people who build MeteorCloud, not for those who use it: below the user docs.
_INTERNAL = (
    "contracts/",
    "docs/architecture.md",
    "docs/authorization/",
    "docs/aws-ci.md",
    "docs/development.md",
    "docs/e2e.md",
    "docs/meteorcli-go.md",
)
_INTERNAL_WEIGHT = 0.6
_SYNONYM_WEIGHT = 0.8


@dataclass(frozen=True)
class DocSection:
    title: str
    path: str  # from the repository root, e.g. docs/fleet/artifacts.md
    url: str
    text: str


def slugify(heading: str, *, github: bool = False) -> str:
    """The id the console's docs page (console/src/docs/render.ts) or GitHub gives a heading."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading)  # links show only their text
    # Every third part is what a code span holds: shown as it is. Tags elsewhere disappear.
    parts = re.split(r"(`+)(.+?)\1", text)
    shown = "".join(
        part if index % 3 == 2 else re.sub(r"<[^>]+>", "", part) for index, part in enumerate(parts) if index % 3 != 1
    )
    if not github:
        # The console strips punctuation from the escaped text, so "&" leaves "amp" behind.
        shown = html.escape(shown).replace("&#x27;", "&#39;")
    kept = "-_" if github else "-"
    shown = "".join(char for char in shown.lower() if char.isalnum() or char.isspace() or char in kept)
    return re.sub(r"\s", "-", shown.strip())


def _stem(word: str) -> str:
    """Enough for connect/connecting, registry/registries, log/logging. Not real stemming."""
    if not word.isalpha() or len(word) < 4 or word.endswith("ss"):
        return word
    if word.endswith("ies"):
        return word[:-3] + "y"
    for suffix in ("ations", "ation", "ments", "ment", "ings", "ing", "ed", "es", "s"):
        stem = word.removesuffix(suffix)
        if stem != word and len(stem) >= 3:
            # stopp(ed), runn(ing); but install(ing), process(ing).
            if suffix in ("ings", "ing", "ed") and stem[-1] == stem[-2] and stem[-1] not in "ls":
                stem = stem[:-1]
            word = stem
            break
    return word.rstrip("e") if len(word) > 4 else word


_SYNONYM_STEMS = {_stem(word): tuple(_stem(other) for other in others) for word, others in _SYNONYMS.items()}


def tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    text = re.sub(r"\b(\w+?)(n['’]t|['’](?:s|re|ve|ll|d|m|t))\b", r"\1", text.lower())  # doesn't -> does
    for word in _WORD_RE.findall(text):
        if word in _STOPWORDS:
            continue
        tokens.append(_stem(word))
        parts = re.split(r"[._-]", word)
        if len(parts) > 1:  # device.read is found by "device.read" and by "device"
            tokens.extend(_stem(part) for part in parts if part not in _STOPWORDS)
    return tokens


def _chunks(lines: list[str]) -> Iterator[str]:
    """Pieces of at most MAX_SECTION_CHARS, cut between lines."""
    piece: list[str] = []
    size = 0
    for line in lines:
        for start in range(0, len(line) or 1, MAX_SECTION_CHARS):
            part = line[start : start + MAX_SECTION_CHARS]
            if size + len(part) + 1 > MAX_SECTION_CHARS and piece:
                yield "\n".join(piece).strip()
                piece, size = [], 0
            piece.append(part)
            size += len(part) + 1
    yield "\n".join(piece).strip()


def split_sections(path: str, markdown: str) -> list[DocSection]:
    """One page as sections, cut at headings (not at ``#`` lines inside code blocks)."""
    sections: list[DocSection] = []
    trail: list[tuple[int, str]] = []
    seen: Counter[str] = Counter()
    anchor = ""
    lines: list[str] = []

    def flush() -> None:
        title = " › ".join(name for _, name in trail) or path
        base = f"/{path}" if path.startswith("docs/") else f"{CONTRACTS_URL}{path}"
        url = f"{base}#{anchor}" if anchor else base
        for chunk in _chunks(lines):
            if chunk:
                sections.append(DocSection(title=title, path=path, url=url, text=chunk))

    fence = ""
    for line in markdown.splitlines():
        marker = re.match(r"\s*(`{3,}|~{3,})", line)
        if marker and not fence:
            fence = marker.group(1)
        elif marker and marker.group(1).startswith(fence):
            fence = ""
        heading = None if fence or marker else _HEADING_RE.match(line)
        if heading is None:
            lines.append(line)
            continue
        flush()
        lines = []
        level = len(heading.group(1))
        slug = slugify(heading.group(2), github=not path.startswith("docs/")) or "section"
        anchor = f"{slug}-{seen[slug]}" if seen[slug] else slug
        seen[slug] += 1
        name = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading.group(2)).replace("`", "")
        trail = [(depth, text) for depth, text in trail if depth < level] + [(level, name)]
    flush()
    return sections


class DocsIndex:
    def __init__(self, sections: list[DocSection]) -> None:
        self.sections = sections
        self._counts: list[Counter[str]] = []
        for section in sections:
            page, _, headings = section.title.partition(" › ")
            counts = Counter(tokenize(section.text))
            for token in tokenize(headings):
                counts[token] += _HEADING_WEIGHT
            for token in tokenize(page):
                counts[token] += _TITLE_WEIGHT
            self._counts.append(counts)
        self._lengths = [counts.total() for counts in self._counts]
        self._average = sum(self._lengths) / len(sections) if sections else 1.0
        self._postings: dict[str, list[int]] = {}
        for index, counts in enumerate(self._counts):
            for token in counts:
                self._postings.setdefault(token, []).append(index)

    def search(self, query: str, limit: int = 5) -> list[DocSection]:
        # A synonym counts for less than the word the user typed.
        weights: dict[str, float] = {}
        for token in tokenize(query[:500]):
            weights[token] = 1.0
            for synonym in _SYNONYM_STEMS.get(token, ()):
                weights.setdefault(synonym, _SYNONYM_WEIGHT)
        scores: Counter[int] = Counter()
        for token, weight in weights.items():
            postings = self._postings.get(token, [])
            idf = math.log(1 + (len(self.sections) - len(postings) + 0.5) / (len(postings) + 0.5))
            for index in postings:
                count = self._counts[index][token]
                norm = _K1 * (1 - _B + _B * self._lengths[index] / self._average)
                scores[index] += weight * idf * count * (_K1 + 1) / (count + norm)
        for index in scores:
            if self.sections[index].path.startswith(_INTERNAL):
                scores[index] *= _INTERNAL_WEIGHT
        found: dict[str, DocSection] = {}
        for index, _ in scores.most_common():
            # The best piece of a long section stands for it.
            found.setdefault(self.sections[index].url, self.sections[index])
            if len(found) == limit:
                break
        return list(found.values())


def find_docs_root(start: Path = Path(__file__)) -> Path | None:
    """The folder that holds docs/: the repository in a checkout, ``/`` in the image."""
    return next((parent for parent in start.resolve().parents if (parent / "docs" / "README.md").is_file()), None)


def load_sections(root: Path) -> list[DocSection]:
    files = sorted((root / "docs").rglob("*.md")) + sorted((root / "contracts").glob("*.md"))
    sections: list[DocSection] = []
    for file in files:
        path = file.relative_to(root).as_posix()
        # Plans for later would be read as features that exist.
        if path.startswith(("docs/future/", "docs/future-plans")):
            continue
        sections.extend(split_sections(path, file.read_text(encoding="utf-8")))
    return sections


@lru_cache(maxsize=1)
def get_docs_index() -> DocsIndex | None:
    """None when this installation has no docs folder."""
    root = find_docs_root()
    if root is None:
        logger.warning("docs/ was not found; the assistant answers how-to questions without it")
        return None
    return DocsIndex(load_sections(root))
