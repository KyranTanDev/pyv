"""Run by MkDocs: puts the Markdown that docs/llms.txt links to on the site as it is, beside its pages."""

import shutil
from pathlib import Path


def on_post_build(config, **_):
    for page in (Path(config["docs_dir"]) / "llms").glob("*.md"):
        shutil.copy(page, Path(config["site_dir"]) / "llms")
