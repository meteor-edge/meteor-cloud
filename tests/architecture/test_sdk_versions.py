"""scripts/sdk_versions.py: SDK version places agree, release tags are checked."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))
from sdk_versions import SOURCES, check_tag, check_tree, main, parse_tag


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A copy of only the files that name SDK versions."""
    for places in SOURCES.values():
        for name, _ in places:
            rel = name.split(" (")[0]
            dest = tmp_path / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / rel, dest)
    shutil.copyfile(REPO / "sdk/go/go.mod", tmp_path / "sdk/go/go.mod")
    return tmp_path


def test_this_repository_agrees() -> None:
    found, problems = check_tree(REPO)
    assert problems == []
    assert set(found) == {"go", "typescript", "cpp", "python"}


@pytest.mark.parametrize(
    ("tag", "want"),
    [
        ("sdk/go/v0.1.0", ("go", "0.1.0")),
        ("refs/tags/sdk/typescript/v1.2.3", ("typescript", "1.2.3")),
        ("sdk/cpp/v0.2.0-rc.1", ("cpp", "0.2.0-rc.1")),
    ],
)
def test_parse_tag(tag: str, want: tuple[str, str]) -> None:
    assert parse_tag(tag) == want


@pytest.mark.parametrize("tag", ["sdk/python/v0.1.0", "sdk/go/0.1.0", "sdk/go/v1.2", "agent-v0.5.0", "sdk/go/v1.0.0/x"])
def test_parse_tag_refuses(tag: str) -> None:
    with pytest.raises(ValueError):
        parse_tag(tag)


def test_tag_must_match_the_files(tree: Path) -> None:
    found, _ = check_tree(tree)
    sdk, version, problems = check_tag(tree, f"sdk/go/v{found['go']}")
    assert (sdk, version, problems) == ("go", found["go"], [])
    _, _, problems = check_tag(tree, "sdk/go/v99.0.0")
    assert problems and "99.0.0" in problems[0]


def test_a_place_that_disagrees_is_reported(tree: Path) -> None:
    ts = tree / "sdk/typescript/src/transport.ts"
    ts.write_text(ts.read_text().replace('VERSION = "', 'VERSION = "9.', 1))
    _, problems = check_tree(tree)
    assert len(problems) == 1 and problems[0].startswith("typescript:")
    found, _ = check_tree(tree)
    _, _, problems = check_tag(tree, f"sdk/typescript/v{found['typescript']}")
    assert problems
    # Another SDK's tag is not blocked by it.
    _, _, problems = check_tag(tree, f"sdk/cpp/v{found['cpp']}")
    assert problems == []


def test_a_missing_version_is_reported(tree: Path) -> None:
    (tree / "sdk/go/transport.go").write_text("package meteorcloud\n")
    _, problems = check_tree(tree)
    assert problems == ["go: no version found in sdk/go/transport.go"]


def test_main_prints_outputs_for_a_tag(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    found, _ = check_tree(tree)
    assert main(["--root", str(tree), "--tag", f"sdk/cpp/v{found['cpp']}"]) == 0
    assert capsys.readouterr().out == f"sdk=cpp\nversion={found['cpp']}\n"
    assert main(["--root", str(tree), "--tag", "sdk/cpp/v0.0.0-nope"]) == 1


def test_cpp_has_no_pre_releases(tree: Path) -> None:
    _, _, problems = check_tag(tree, "sdk/cpp/v0.1.0-rc.1")
    assert any("suffix" in p for p in problems)


def test_go_v2_needs_a_major_version_module_path(tree: Path) -> None:
    go = tree / "sdk/go/transport.go"
    go.write_text(go.read_text().replace('const Version = "', 'const Version = "2.0.0" // was "', 1))
    found, _ = check_tree(tree)
    assert found["go"] == "2.0.0"
    _, _, problems = check_tag(tree, "sdk/go/v2.0.0")
    assert problems and "/v2" in problems[0]
    mod = tree / "sdk/go/go.mod"
    mod.parent.mkdir(parents=True, exist_ok=True)
    mod.write_text("module github.com/meteor-edge/meteor-cloud/sdk/go/v2\n\ngo 1.23\n")
    assert check_tag(tree, "sdk/go/v2.0.0")[2] == []
