"""The eval fixtures read as the spec says: right counts, no findings, and valid files."""

import hashlib
import shutil
from pathlib import Path

import pytest
import yaml

from knowr.files import FileError
from knowr.instance import Space, duplicate_claims

FIXTURES = Path(__file__).resolve().parent.parent / "eval" / "fixtures"
EXPECTED = {"basic": (7, 22), "empty": (0, 0), "team": (1, 2), "library": (15, 41)}


@pytest.mark.parametrize("name", EXPECTED)
def test_fixture_pages_and_claims(name):
    space = Space(name, FIXTURES / name)
    pages = space.read_pages()
    claims = [claim for page in pages for claim in page.claims]
    assert (len(pages), len(claims)) == EXPECTED[name]
    assert [finding for page in pages for finding in page.findings] + duplicate_claims(pages) == []
    manifest = yaml.safe_load((FIXTURES / f"{name}.yaml").read_text())
    assert {claim.id for claim in claims} == set(manifest["claims"])


@pytest.mark.parametrize("name", EXPECTED)
def test_fixture_config_rules_and_envelopes_are_valid(name):
    space = Space(name, FIXTURES / name)
    assert space.config["version"] == 0
    assert space.approvals["version"] == 0
    for raw_path in space.raw_paths():
        envelope = space.envelope(raw_path)
        assert envelope["sha256"] == hashlib.sha256((space.root / raw_path).read_bytes()).hexdigest()


@pytest.mark.parametrize("name", EXPECTED)
def test_fixture_claims_cite_lines_that_exist(name):
    space = Space(name, FIXTURES / name)
    raw = {path: len((space.root / path).read_text().splitlines()) for path in space.raw_paths()}
    for page in space.read_pages():
        for claim in page.claims:
            for source in claim.footnote.sources:
                assert source.path in raw, f"{page.path}: {claim.id} cites a missing file"
                assert source.end <= raw[source.path], f"{page.path}: {claim.id} cites lines past the end"


@pytest.fixture
def broken(tmp_path):
    copy = tmp_path / "basic"
    shutil.copytree(FIXTURES / "basic", copy)
    return Space("basic", copy)


def test_a_broken_config_names_the_file_line_and_key(broken):
    config = broken.root / ".knowr" / "config.yaml"
    config.write_text(config.read_text().replace("include_unprocessed: true", "include_unprocessed: maybe"))
    with pytest.raises(FileError) as caught:
        broken.config
    assert str(caught.value) == "basic/.knowr/config.yaml, line 6, ask.include_unprocessed: expected true or false, got 'maybe'"


def test_broken_rules_name_the_file_line_and_key(broken):
    approvals = broken.root / ".knowr" / "approvals.yaml"
    approvals.write_text(approvals.read_text() + "  - path: pages/*/work/**\n    action: never\n")
    with pytest.raises(FileError) as caught:
        broken.approvals
    assert str(caught.value).startswith("basic/.knowr/approvals.yaml, line ")
    assert str(caught.value).endswith(".action: expected one of auto, auto-if-additive, review; got 'never'")


def test_a_broken_envelope_names_the_file_and_key(broken):
    raw_path = broken.raw_paths()[0]
    envelope = (broken.root / raw_path).with_suffix(".json")
    envelope.write_text(envelope.read_text().replace('"token": null,', '"token": 7,'))
    with pytest.raises(FileError) as caught:
        broken.envelope(raw_path)
    assert str(caught.value) == f"basic/{Path(raw_path).with_suffix('.json')}, token: expected text or nothing, got 7"
