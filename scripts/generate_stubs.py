#!/usr/bin/env python3
"""Generate static HTML redirect stubs from scripts/redirects.json."""

from __future__ import annotations

import argparse
import html
import json
import re
from pathlib import Path

# Directories of this repository that are not redirects.
PROTECTED = {"docs", "scripts"}


def render_stub(new_repo: str, target_url: str) -> str:
    escaped_repo = html.escape(new_repo, quote=True)
    escaped_url = html.escape(target_url, quote=True)
    return (
        "<!doctype html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        f"<title>Moved to {escaped_repo}</title>\n"
        f'<link rel="canonical" href="{escaped_url}">\n'
        # A meta refresh drops the #section and ?query of an old link; the script keeps them.
        # The refresh is for browsers without scripts: beside the script it could win the race.
        f"<script>location.replace({json.dumps(target_url)} + location.search + location.hash)</script>\n"
        f'<noscript><meta http-equiv="refresh" content="0; url={escaped_url}"></noscript>\n'
        "</head>\n"
        "<body>\n"
        f'<p>This page moved to <a href="{escaped_url}">{escaped_url}</a>.</p>\n'
        "</body>\n"
        "</html>\n"
    )


def expected_stubs(root: Path) -> tuple[dict[Path, tuple[str, str]], list[Path]]:
    manifest_path = root / "scripts" / "redirects.json"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    base_url = data["base_url"].rstrip("/")
    stubs: dict[Path, tuple[str, str]] = {}
    managed_dirs: list[Path] = []

    for entry in data["renames"]:
        old_repo = entry["from"]
        new_repo = entry["to"]
        # generate() deletes unlisted files under these directories, so a bad name must stop here.
        for name in (old_repo, new_repo):
            if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]*", name):
                raise ValueError(f"Invalid repository name {name!r}")
        if old_repo in PROTECTED or (root / old_repo).is_symlink():
            raise ValueError(f"{old_repo!r} is not a redirect directory")
        managed_dirs.append(root / old_repo)
        for rel in entry["paths"]:
            if rel and (rel.startswith("/") or not rel.endswith("/") or ".." in rel.split("/")):
                raise ValueError(f"Invalid relative path {rel!r} for {old_repo}")
            stub_path = root / old_repo / rel / "index.html" if rel else root / old_repo / "index.html"
            target_url = f"{base_url}/{new_repo}/{rel}"
            stubs[stub_path] = (new_repo, target_url)

    return stubs, managed_dirs


def generate(root: Path) -> tuple[int, int]:
    stubs, managed_dirs = expected_stubs(root)
    written = 0
    removed = 0

    for stub_path, (new_repo, target_url) in sorted(stubs.items()):
        stub_path.parent.mkdir(parents=True, exist_ok=True)
        content = render_stub(new_repo, target_url)
        if not stub_path.exists() or stub_path.read_text(encoding="utf-8") != content:
            stub_path.write_text(content, encoding="utf-8")
            written += 1

    expected_set = set(stubs.keys())
    for managed_dir in managed_dirs:
        if not managed_dir.exists():
            continue
        for path in sorted(managed_dir.rglob("*"), reverse=True):
            if path.is_file() and path not in expected_set:
                path.unlink()
                removed += 1
            elif path.is_dir() and not any(path.iterdir()):
                path.rmdir()

    return written, removed


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate static redirect stub pages.")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Repository root directory.",
    )
    args = parser.parse_args()
    written, removed = generate(args.root.resolve())
    print(f"Generated stubs: {written} written/updated, {removed} stale removed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
