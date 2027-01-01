"""Tests of update-catalog.py with a fake registry (no network): python3 -m unittest discover scripts/hub"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location("update_catalog", Path(__file__).with_name("update-catalog.py"))
assert _spec and _spec.loader
update_catalog = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(update_catalog)

OLD_DIGEST = "sha256:" + "a" * 64
INDEX = {
    "mediaType": "application/vnd.oci.image.index.v1+json",
    "manifests": [
        {"platform": {"os": "linux", "architecture": "amd64"}},
        {"platform": {"os": "linux", "architecture": "arm64"}},
        {"platform": {"os": "linux", "architecture": "arm", "variant": "v7"}},
    ],
}
INDEX_BYTES = json.dumps(INDEX).encode()
NEW_DIGEST = f"sha256:{hashlib.sha256(INDEX_BYTES).hexdigest()}"

APP = """schema = 1
slug = "broker"
title = "Broker"
version = "2.1.4-1"
architectures = ["amd64", "arm64", "armv7"]
upstream = {{ registry = "docker.io", repository = "eclipse-mosquitto", tag_pattern = '^\\d+\\.\\d+\\.\\d+-alpine$', track = "{track}" }}

[[stack.services]]
name = "mosquitto"
image = "eclipse-mosquitto:2.1.4-alpine"
image_digest = "{digest}"
"""


class FakeRegistry:
    def __init__(self, tags: list[str], index: bytes = INDEX_BYTES) -> None:
        self.tags, self.index, self.urls = tags, index, []

    def get(self, url: str, token: str | None):
        self.urls.append(url)
        if "/tags/list" in url:
            if "last=" not in url:
                half = len(self.tags) // 2
                link = '</v2/library/eclipse-mosquitto/tags/list?n=1000&last=x>; rel="next"'
                return 200, {"Link": link}, json.dumps({"tags": self.tags[:half]}).encode()
            return 200, {}, json.dumps({"tags": self.tags[len(self.tags) // 2 :]}).encode()
        return 200, {}, self.index


class UpdateCatalogTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.real_get = update_catalog.images._get
        self.addCleanup(setattr, update_catalog.images, "_get", self.real_get)
        self.addCleanup(setattr, update_catalog, "ROOT", update_catalog.ROOT)
        update_catalog.ROOT = self.tmp

    def app(self, track: str = "minor") -> Path:
        folder = self.tmp / "broker"
        folder.mkdir()
        (folder / "app.toml").write_text(APP.format(track=track, digest=OLD_DIGEST))
        return folder

    def registry(self, tags: list[str], index: bytes = INDEX_BYTES) -> FakeRegistry:
        fake = FakeRegistry(tags, index)
        update_catalog.images._get = fake.get
        return fake

    def test_newest_follows_track(self) -> None:
        tags = ["2.1.4-alpine", "2.1.9-alpine", "2.2.0-alpine", "3.0.0-alpine", "2.3.0", "latest"]
        pattern = r"^\d+\.\d+\.\d+-alpine$"
        self.assertEqual(
            update_catalog.newest("2.1.4-alpine", tags, pattern, "patch"), ("2.1.9-alpine", "3.0.0-alpine")
        )
        self.assertEqual(
            update_catalog.newest("2.1.4-alpine", tags, pattern, "minor"), ("2.2.0-alpine", "3.0.0-alpine")
        )
        self.assertEqual(
            update_catalog.newest("2.1.4-alpine", tags, pattern, "major"), ("3.0.0-alpine", "3.0.0-alpine")
        )
        self.assertEqual(update_catalog.newest("3.0.0-alpine", tags, pattern, "major"), (None, None))
        # Numbers, not text: 2.10 is newer than 2.9.
        self.assertEqual(update_catalog.newest("2.9.0", ["2.10.0", "2.9.1"], r"^[\d.]+$", "minor")[0], "2.10.0")

    def test_pins_tag_digest_and_version_across_tag_pages(self) -> None:
        folder = self.app()
        fake = self.registry(["2.1.4-alpine", "2.1.5-alpine", "2.2.1-alpine", "3.0.0-alpine"])
        item, problems = update_catalog.update(folder, write=True)
        self.assertEqual(problems, [])
        self.assertEqual((item["old"], item["new"], item["major"]), ("2.1.4-alpine", "2.2.1-alpine", False))
        self.assertTrue(any("last=" in url for url in fake.urls))
        text = (folder / "app.toml").read_text()
        self.assertIn('image = "eclipse-mosquitto:2.2.1-alpine"', text)
        self.assertIn(f'image_digest = "{NEW_DIGEST}"', text)
        self.assertIn('version = "2.2.1-1"', text)

    def test_nothing_newer_changes_nothing(self) -> None:
        folder = self.app()
        before = (folder / "app.toml").read_text()
        self.registry(["2.1.3-alpine", "2.1.4-alpine", "latest"])
        self.assertEqual(update_catalog.update(folder, write=True), (None, []))
        self.assertEqual((folder / "app.toml").read_text(), before)

    def test_missing_architecture_is_a_problem_not_an_update(self) -> None:
        folder = self.app()
        before = (folder / "app.toml").read_text()
        amd64_only = {"manifests": [INDEX["manifests"][0]]}
        self.registry(["2.1.5-alpine"], json.dumps(amd64_only).encode())
        item, problems = update_catalog.update(folder, write=True)
        self.assertIsNone(item)
        self.assertIn("has no arm64, armv7", problems[0])
        self.assertEqual((folder / "app.toml").read_text(), before)

    def test_platform_image_updates_its_dockerfile(self) -> None:
        folder = self.app()
        toml = (folder / "app.toml").read_text()
        toml = toml.replace(
            'image = "eclipse-mosquitto:2.1.4-alpine"\nimage_digest = "' + OLD_DIGEST + '"',
            'image = "hub-broker"\nplatform_image = true',
        )
        (folder / "app.toml").write_text(toml)
        images_dir = self.tmp / "hub-images"
        (images_dir / "broker").mkdir(parents=True)
        dockerfile = images_dir / "broker" / "Dockerfile"
        dockerfile.write_text(f"# comment\nARG UPSTREAM=eclipse-mosquitto:2.1.4-alpine@{OLD_DIGEST}\nFROM ${{UPSTREAM}}\nUSER 1000\n")
        original = update_catalog.HUB_IMAGES
        update_catalog.HUB_IMAGES = images_dir
        self.addCleanup(setattr, update_catalog, "HUB_IMAGES", original)
        self.registry(["2.1.6-alpine"])
        item, problems = update_catalog.update(folder, write=True)
        self.assertEqual(problems, [])
        self.assertEqual(item["files"], ["broker/app.toml", "hub-images/broker/Dockerfile"])
        self.assertIn(f"ARG UPSTREAM=eclipse-mosquitto:2.1.6-alpine@{NEW_DIGEST}\nFROM ${{UPSTREAM}}\n", dockerfile.read_text())
        self.assertIn('version = "2.1.6-1"', (folder / "app.toml").read_text())

    def test_nothing_is_written_when_a_part_cannot_be(self) -> None:
        """A half-written app would look up to date in the next run."""
        folder = self.app()
        original = (folder / "app.toml").read_text()
        variant = (
            '\n[[variants]]\nkey = "pi"\n[variants.image]\nservice = "mosquitto"\n'
            f'tag = "2.1.4-alpine"\ndigest = "{OLD_DIGEST}"\n'
        )
        self.registry(["2.1.5-alpine"])
        for text, problem in (
            (original + variant, "variant pi"),
            (original.replace('version = "2.1.4-1"', "version = '2.1.4-1'"), "version line"),
        ):
            (folder / "app.toml").write_text(text)
            item, problems = update_catalog.update(folder, write=True)
            self.assertIsNone(item)
            self.assertIn(problem, problems[0])
            self.assertEqual((folder / "app.toml").read_text(), text)

    def test_writes_the_release_an_earlier_run_found(self) -> None:
        folder = self.app(track="major")
        self.registry(["2.1.5-alpine", "3.0.0-alpine"])
        item, problems = update_catalog.update(folder, write=True, tag="2.1.5-alpine")
        self.assertEqual((item["new"], item["major"], problems), ("2.1.5-alpine", False, []))
        item, problems = update_catalog.update(folder, write=True, tag="2.1.5-alpine")
        self.assertIsNone(item)
        self.assertIn("is not an update of", problems[0])

    def test_a_tag_list_that_does_not_end_is_a_problem(self) -> None:
        folder = self.app()
        self.registry(["2.1.4-alpine", "2.1.5-alpine"])
        self.addCleanup(setattr, update_catalog, "MAX_TAG_PAGES", update_catalog.MAX_TAG_PAGES)
        update_catalog.MAX_TAG_PAGES = 1
        item, problems = update_catalog.update(folder, write=True)
        self.assertIsNone(item)
        self.assertIn("not complete", problems[0])

    def test_variant_on_the_same_tag_moves_with_it(self) -> None:
        folder = self.app()
        with (folder / "app.toml").open("a") as manifest:
            manifest.write(
                f'\n[[variants]]\nkey = "pi"\nimage = {{ service = "mosquitto", tag = "2.1.4-alpine", digest = "{OLD_DIGEST}" }}\n'
                f'\n[[variants]]\nkey = "gpu"\nimage = {{ service = "mosquitto", tag = "2.1.4-gpu", digest = "{OLD_DIGEST}" }}\n'
            )
        self.registry(["2.1.5-alpine"])
        item, problems = update_catalog.update(folder, write=True)
        self.assertEqual((problems, item["variants_by_hand"]), ([], ["gpu"]))
        text = (folder / "app.toml").read_text()
        self.assertIn(f'service = "mosquitto", tag = "2.1.5-alpine", digest = "{NEW_DIGEST}"', text)
        self.assertIn(f'service = "mosquitto", tag = "2.1.4-gpu", digest = "{OLD_DIGEST}"', text)

    def test_image_names_follow_the_registry(self) -> None:
        hub = update_catalog.image_names({"registry": "docker.io", "repository": "eclipse-mosquitto"})
        self.assertIn("eclipse-mosquitto", hub)
        self.assertIn("docker.io/library/eclipse-mosquitto", hub)
        ghcr = update_catalog.image_names({"registry": "ghcr.io", "repository": "org/app"})
        self.assertEqual(ghcr, {"ghcr.io/org/app"})


if __name__ == "__main__":
    unittest.main()
