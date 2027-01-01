"""File operations for the agent's tools. Runs inside the container.

The host never opens workspace files itself. The agent could replace one with a link
to a file outside its workspace, and here such a link leads nowhere.
"""

import hashlib
import io
import json
import sys
from pathlib import Path

WORKSPACE = Path("/workspace")


def write(path: str) -> None:
    """Write stdin to a file."""
    target = WORKSPACE / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(sys.stdin.buffer.read())


def edit(path: str) -> None:
    """Replace one exact occurrence of a string."""
    request = json.load(sys.stdin)
    target = WORKSPACE / path
    text = target.read_text()
    count = text.count(request["old"])
    if count != 1:
        sys.exit(f"old text must appear exactly once in {path}; found {count}")
    target.write_text(text.replace(request["old"], request["new"]))


def image(path: str) -> None:
    """Print an image as a PNG no larger than the model can use."""
    from PIL import Image

    with Image.open(WORKSPACE / path) as picture:
        picture.thumbnail((1568, 1568))
        picture.convert("RGBA").save(sys.stdout.buffer, "PNG")


def text(kind: str) -> None:
    """Print the text of the document on stdin."""
    data = sys.stdin.buffer.read()
    if kind == "pdf":
        import pypdfium2

        pages = pypdfium2.PdfDocument(io.BytesIO(data))
        parts = [
            f"[page {number}]\n{page.get_textpage().get_text_bounded()}"
            for number, page in enumerate(pages, 1)
        ]
        result = "\n\n".join(parts)
    elif kind == "html":
        import re

        from bs4 import BeautifulSoup
        from markdownify import MarkdownConverter

        soup = BeautifulSoup(data, "html.parser")
        for tag in soup(["script", "style", "noscript", "svg", "nav", "img"]):
            tag.decompose()
        result = MarkdownConverter(heading_style="ATX").convert_soup(soup)
        result = re.sub(r"\n\s*\n+", "\n\n", result).strip()
    else:
        result = data.decode("utf-8", "replace")
    sys.stdout.buffer.write(result.encode("utf-8", "replace"))


def manifest() -> None:
    """Print the size and SHA-256 of files. Reads a JSON list of paths, or [] for all.

    Directories are expanded, links are skipped, and missing paths are left out.
    """
    requested = [WORKSPACE / path for path in json.load(sys.stdin)] or [WORKSPACE]
    files: dict[str, dict] = {}
    for path in requested:
        for file in sorted(path.rglob("*")) if path.is_dir() else [path]:
            if file.is_symlink() or not file.is_file():
                continue
            with file.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            name = str(file.relative_to(WORKSPACE))
            files[name] = {"bytes": file.stat().st_size, "sha256": digest}
    print(json.dumps(files))


if __name__ == "__main__":
    command, *arguments = sys.argv[1:]
    {"write": write, "edit": edit, "image": image, "text": text, "manifest": manifest}[
        command
    ](*arguments)
