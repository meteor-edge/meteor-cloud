"""Docs search: sections, links the console can open, and answers to real questions."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.assistant import docs_index
from app.assistant.docs_index import (
    MAX_SECTION_CHARS,
    DocsIndex,
    find_docs_root,
    get_docs_index,
    load_sections,
    slugify,
    split_sections,
    tokenize,
)

ANCHORS = json.loads(
    (Path(__file__).resolve().parents[4] / "console" / "src" / "docs" / "anchors.json").read_text(encoding="utf-8")
)

PAGE = """Intro line.

# Devices

About devices.

## Add a *device*

```bash
# not a heading
run
```

### With a token

Use a token.

## Add a device

Again.
"""


@pytest.mark.parametrize(("heading", "anchor"), ANCHORS.items())
def test_anchors_are_the_ids_the_console_gives_headings(heading: str, anchor: str) -> None:
    """console/src/docs/Docs.test.tsx checks the same file against the page renderer."""
    assert slugify(heading) == anchor


def test_pages_are_cut_at_headings_but_not_inside_code() -> None:
    sections = split_sections("docs/a.md", PAGE)
    assert [(s.title, s.url) for s in sections] == [
        ("docs/a.md", "/docs/a.md"),
        ("Devices", "/docs/a.md#devices"),
        ("Devices › Add a *device*", "/docs/a.md#add-a-device"),
        ("Devices › Add a *device* › With a token", "/docs/a.md#with-a-token"),
        ("Devices › Add a device", "/docs/a.md#add-a-device-1"),
    ]
    assert "# not a heading" in sections[2].text


def test_long_sections_are_cut_and_found_once() -> None:
    body = "\n".join(f"zebra line {n}" for n in range(500)) + "\n" + "x" * (3 * MAX_SECTION_CHARS)
    sections = split_sections("docs/long.md", f"# Long\n\n{body}")
    assert len(sections) > 3
    assert max(len(s.text) for s in sections) <= MAX_SECTION_CHARS
    assert len(DocsIndex(sections).search("zebra")) == 1


def test_contracts_link_to_github_and_its_heading_ids() -> None:
    page = "## Plane (`DATA_PLANE_URL`)\n\nx\n\n## `POST /a/<hook>`\n\ny"
    assert [s.url.partition("/blob/master/")[2] for s in split_sections("contracts/a.md", page)] == [
        "contracts/a.md#plane-data_plane_url",
        "contracts/a.md#post-ahook",
    ]


def test_dotted_names_are_found_whole_and_in_parts() -> None:
    assert tokenize("The device.read permission") == ["device.read", "devic", "read", "permission"]


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("connecting devices", "connect device"),
        ("private registries", "private registry"),
        ("policies", "policy"),
        ("logging", "log"),
        ("logs", "log"),
        ("running", "run"),
        ("stopped", "stop"),
        ("installing", "install"),
        ("enrolled", "enroll"),
        ("deployed", "deploy"),
        ("my device doesn't connect", "my device connect"),
        ("What’s an alert", "alert"),
    ],
)
def test_forms_of_a_word_match(one: str, other: str) -> None:
    assert tokenize(one) == tokenize(other)


@pytest.mark.parametrize(
    ("question", "page"),
    [
        ("How do I connect a device?", "docs/getting-started.md"),
        # The examples in an empty chat (console/src/components/assistant/AskAiPanel.tsx).
        ("How do I add a device?", "docs/fleet/device-registration.md"),
        ("How do I create an artifact?", "docs/fleet/artifacts.md"),
        ("What is an artifact?", "docs/concepts.md"),
        ("How do I deploy software to my devices?", "docs/fleet/deployments.md"),
        ("what is a registration token", "docs/fleet/registration-tokens.md"),
        ("create a rule that alerts when a device goes offline", "docs/rules.md"),
        ("roll back a deployment", "docs/fleet/deployments.md"),
        ("add wifi to a device", "docs/fleet/wifi.md"),
        ("push a docker image", "docs/registry.md"),
        ("export data to S3", "docs/data-plane/exports.md"),
        ("open a terminal on a device", "docs/fleet/connectivity.md"),
        ("install on kubernetes", "docs/kubernetes.md"),
        ("add a rule", "docs/rules.md"),
        ("add an artifact", "docs/fleet/artifacts.md"),
        ("invite someone to my organization", "docs/identity-and-organizations.md"),
        ("how to get notified when a device is offline", "docs/rules.md"),
        ("device logging", "docs/fleet/logs.md"),
        ("private registries", "docs/registry.md"),
        ("rule definition actions schema", "contracts/rules-v1.md"),
    ],
)
def test_real_questions_find_their_page(question: str, page: str) -> None:
    index = get_docs_index()
    assert index is not None
    assert page in [section.path for section in index.search(question)]


def test_plans_are_left_out() -> None:
    index = get_docs_index()
    assert index is not None
    assert not [s.path for s in index.sections if s.path.startswith("docs/future")]


@pytest.mark.parametrize("query", ["", "the a of", "🙂", "qwertyuiop"])
def test_nothing_to_find(query: str) -> None:
    index = get_docs_index()
    assert index is not None
    assert index.search(query) == []


def test_finds_the_image_layout(tmp_path: Path) -> None:
    """In the image the code is /app/app and the docs are /docs."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "README.md").write_text("# Start\n\nHello")
    module = tmp_path / "app" / "app" / "assistant" / "docs_index.py"
    module.parent.mkdir(parents=True)
    module.touch()
    assert find_docs_root(module) == tmp_path
    # No contracts folder is fine.
    assert [s.title for s in load_sections(tmp_path)] == ["Start"]


def test_missing_docs_are_not_an_error(monkeypatch) -> None:
    monkeypatch.setattr(docs_index, "find_docs_root", lambda: None)
    get_docs_index.cache_clear()
    try:
        assert get_docs_index() is None
    finally:
        get_docs_index.cache_clear()
