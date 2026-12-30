"""The documentation says what pyv really does: its links lead somewhere, and its first examples print what they say."""

import re
from pathlib import Path

import pytest

import pyv
from pyv.cli import main

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
# The guide is for people. docs/llms.txt lists the pages for AI agents, which say everything.
GUIDE = sorted(DOCS.glob("*.md"))
REFERENCE = sorted((DOCS / "llms").glob("*.md"))
PAGES = [ROOT / "README.md", DOCS / "llms.txt", *GUIDE, *REFERENCE]


def blocks(page: Path, language: str) -> list[str]:
    return re.findall(rf"^```{language}\n(.*?)^```", page.read_text(), flags=re.S | re.M)


def anchors(page: Path) -> set[str]:
    text = re.sub(r"^```.*?^```", "", page.read_text(), flags=re.S | re.M)
    titles = re.findall(r"^#+ (.+)$", text, flags=re.M)
    return {re.sub(r"[^\w\- ]", "", title.lower()).strip().replace(" ", "-") for title in titles}


@pytest.mark.parametrize("page", PAGES, ids=lambda page: str(page.relative_to(ROOT)))
def test_every_link_leads_somewhere(page):
    ours = "https://github.com/KyranTanDev/pyv/blob/main/"
    for link in re.findall(r"\]\(([^)\s]+)\)", page.read_text()):
        if link.startswith(ours):
            assert (ROOT / link.removeprefix(ours)).is_file(), link
        elif not link.startswith("http"):
            name, _, anchor = link.partition("#")
            target = page.parent / name if name else page
            assert target.is_file(), link
            assert not anchor or anchor in anchors(target), link


@pytest.mark.parametrize(
    ("page", "code", "said"),
    [("README.md", 0, 0), ("docs/llms/getting-started.md", 0, 0)],
)
def test_the_first_example_prints_what_the_page_says(tmp_path, capsys, page, code, said):
    page = ROOT / page
    shown = blocks(page, "text")[said]
    command, _, expected = shown.partition("\n")
    name, *flags = command.removeprefix("$ pyv ").split()
    (tmp_path / name).write_text(blocks(page, "python")[code])
    main([str(tmp_path / name), "--workers", "1", *flags])
    assert expected.strip() in capsys.readouterr().out


def named(text: str) -> dict[str, str]:
    """The files a page shows: each code block that begins with a comment such as `# shop.py`."""
    found = re.findall(r"^```python\n(# (\w+\.py)\n.*?)^```", text, flags=re.S | re.M)
    return {name: code for code, name in found}


RUNS = [
    pytest.param(page, shown, id=f"{page.stem}: {shown.partition(chr(10))[0]}")
    for page in GUIDE
    for shown in blocks(page, "text")
    if shown.startswith("$ pyv ")
]


@pytest.mark.parametrize(("page", "shown"), RUNS)
def test_every_run_in_the_guide_prints_what_the_page_says(tmp_path, capsys, page, shown):
    command, _, expected = shown.partition("\n")
    name, *flags = command.removeprefix("$ pyv ").split()
    files = {}
    for other in [*(other for other in GUIDE if other != page), page]:
        files.update(named(other.read_text()))
    for file, code in files.items():
        (tmp_path / file).write_text(code)
    main([str(tmp_path / name), "--workers", "1", *flags])
    said = capsys.readouterr()
    assert expected.strip() in said.out + said.err


def test_llms_txt_has_the_standards_layout_and_lists_every_page():
    # https://llmstxt.org: a title, a summary in a blockquote, then sections of links.
    text = (DOCS / "llms.txt").read_text()
    assert re.match(r"# pyv\n\n> .+\n\n", text)
    assert len(re.findall(r"^# ", text, flags=re.M)) == 1
    listed = re.findall(r"^- \[[^\]]+\]\(([^)]+)\): .+$", text, flags=re.M)
    assert sorted(listed) == [str(page.relative_to(DOCS).as_posix()) for page in REFERENCE]


@pytest.mark.parametrize("pages", [GUIDE, REFERENCE], ids=["guide", "reference"])
def test_every_public_name_is_documented(pages):
    text = "\n".join(page.read_text() for page in pages)
    names = [*pyv.__all__, *(f"assume.{name}" for name in pyv.assume.__all__)]
    missing = [name for name in names if name not in text]
    assert not missing


@pytest.mark.parametrize("page", ["command-line.md", "llms/cli.md"])
def test_every_option_is_documented(capsys, page):
    with pytest.raises(SystemExit):
        main(["--help"])
    options = set(re.findall(r"--[a-z][a-z-]+", capsys.readouterr().out)) - {"--help"}
    text = (DOCS / page).read_text()
    assert not {option for option in options if option not in text}
