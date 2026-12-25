#!/usr/bin/env python3
"""Validate redirect stubs and robots.txt (offline by default, --live for network checks)."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

from generate_stubs import expected_stubs, render_stub

SEARCH_ENGINE_BOTS = [
    "Googlebot",
    "Bingbot",
    "DuckDuckBot",
    "YandexBot",
    "Baiduspider",
    "Applebot",
    "Slurp",
    "Qwantbot",
    "SeznamBot",
]

OPEN_BOTS = [
    "GPTBot",
    "ClaudeBot",
    "PerplexityBot",
    "OAI-SearchBot",
    "Google-Extended",
    "*",
]

# Beside every redirect target
NORMAL_DOCS_PATHS = ["/", "/Personal-Genome-Pipeline/getting-started/"]


class StubParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.canonicals: list[str] = []
        self.refreshes: list[str] = []
        self.robots: list[str] = []
        self.body_links: list[str] = []
        self._in_body = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        tag = tag.lower()
        if tag == "body":
            self._in_body = True
        elif tag == "link":
            rel = attr_map.get("rel", "").lower().split()
            if "canonical" in rel:
                self.canonicals.append(attr_map.get("href", ""))
        elif tag == "meta":
            http_equiv = attr_map.get("http-equiv", "").lower()
            if http_equiv == "refresh":
                self.refreshes.append(attr_map.get("content", ""))
            if attr_map.get("name", "").lower() == "robots":
                self.robots.append(attr_map.get("content", ""))
        elif tag == "a" and self._in_body:
            if "href" in attr_map:
                self.body_links.append(attr_map["href"])

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "body":
            self._in_body = False


def parse_refresh_url(content: str) -> str | None:
    match = re.match(r"^\s*0\s*;\s*url\s*=\s*(.+?)\s*$", content, re.IGNORECASE)
    if not match:
        return None
    url = match.group(1)
    if len(url) >= 2 and url[0] == url[-1] and url[0] in ("'", '"'):
        url = url[1:-1]
    return url


def check_stubs(root: Path) -> list[str]:
    errors: list[str] = []
    stubs, managed_dirs = expected_stubs(root)
    expected_set = set(stubs.keys())

    # Check missing stubs
    for stub_path in sorted(expected_set):
        if not stub_path.is_file():
            errors.append(f"Missing stub: {stub_path.relative_to(root)}")

    # Check leftover files inside managed directories
    for managed_dir in managed_dirs:
        if not managed_dir.exists():
            errors.append(f"Missing managed directory: {managed_dir.relative_to(root)}")
            continue
        for path in sorted(managed_dir.rglob("*")):
            if path.is_file() and path not in expected_set:
                errors.append(f"Leftover file not in manifest: {path.relative_to(root)}")

    # A rename removed from the manifest leaves its whole directory behind
    for index in sorted(root.glob("*/index.html")):
        if index.parent not in managed_dirs:
            errors.append(f"Leftover directory not in manifest: {index.parent.relative_to(root)}/ (delete it)")

    # Check contents of each existing stub
    for stub_path, (new_repo, expected_url) in sorted(stubs.items()):
        if not stub_path.is_file():
            continue
        rel = stub_path.relative_to(root)
        text = stub_path.read_text(encoding="utf-8")
        parser = StubParser()
        parser.feed(text)

        if text != render_stub(new_repo, expected_url):
            errors.append(f"{rel}: differs from the generated page (run scripts/generate_stubs.py)")

        if not expected_url.endswith("/"):
            errors.append(f"{rel}: expected target does not end with '/': {expected_url}")

        for robots_val in parser.robots:
            if "noindex" in robots_val.lower():
                errors.append(f"{rel}: must not contain noindex (found {robots_val!r})")

        if len(parser.canonicals) != 1:
            errors.append(f"{rel}: expected 1 canonical link, found {len(parser.canonicals)}")
            canonical = None
        else:
            canonical = parser.canonicals[0]

        if len(parser.refreshes) != 1:
            errors.append(f"{rel}: expected 1 meta refresh, found {len(parser.refreshes)}")
            refresh_url = None
        else:
            refresh_url = parse_refresh_url(parser.refreshes[0])
            if refresh_url is None:
                errors.append(f"{rel}: meta refresh is not an instant 0; url=... redirect: {parser.refreshes[0]!r}")

        if len(parser.body_links) != 1:
            errors.append(f"{rel}: expected 1 visible body link, found {len(parser.body_links)}")
            body_link = None
        else:
            body_link = parser.body_links[0]

        if canonical is not None and refresh_url is not None and body_link is not None:
            if len({canonical, refresh_url, body_link}) != 1:
                errors.append(
                    f"{rel}: canonical ({canonical}), refresh ({refresh_url}), and link ({body_link}) disagree"
                )
            elif canonical != expected_url:
                errors.append(f"{rel}: target {canonical} does not match expected {expected_url}")

    return errors


def parse_robots_txt(text: str) -> tuple[list[tuple[list[str], list[tuple[str, str]]]], list[str]]:
    groups: list[tuple[list[str], list[tuple[str, str]]]] = []
    sitemaps: list[str] = []
    cur_agents: list[str] = []
    cur_rules: list[tuple[str, str]] = []
    saw_rule = False

    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if ":" not in line:
            continue
        field, value = line.split(":", 1)
        field = field.strip().lower()
        value = value.strip()

        if field == "sitemap":
            sitemaps.append(value)
        elif field == "user-agent":
            if saw_rule and cur_agents:
                groups.append((cur_agents, cur_rules))
                cur_agents = []
                cur_rules = []
                saw_rule = False
            cur_agents.append(value.lower())
        elif field in ("allow", "disallow"):
            cur_rules.append((field, value))
            saw_rule = True

    if cur_agents:
        groups.append((cur_agents, cur_rules))

    return groups, sitemaps


def pattern_matches(pattern: str, path: str) -> bool:
    if pattern == "":
        return False
    anchored_end = pattern.endswith("$")
    core = pattern[:-1] if anchored_end else pattern
    regex = "^" + ".*".join(re.escape(part) for part in core.split("*"))
    if anchored_end:
        regex += "$"
    return re.match(regex, path) is not None


def is_allowed(groups: list[tuple[list[str], list[tuple[str, str]]]], agent: str, path: str) -> bool:
    agent_l = agent.lower()
    matched_rules: list[tuple[str, str]] = []
    for agents, rules in groups:
        if agent_l in agents:
            matched_rules.extend(rules)

    if not matched_rules and agent_l != "*":
        for agents, rules in groups:
            if "*" in agents:
                matched_rules.extend(rules)

    best_len = -1
    best_allow = True
    for directive, pattern in matched_rules:
        if not pattern:
            continue
        if pattern_matches(pattern, path):
            plen = len(pattern)
            if plen > best_len or (plen == best_len and directive == "allow"):
                best_len = plen
                best_allow = directive == "allow"
    return best_allow


def check_robots(root: Path) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    robots_path = root / "robots.txt"
    if not robots_path.is_file():
        return ["Missing root robots.txt"], []

    groups, sitemaps = parse_robots_txt(robots_path.read_text(encoding="utf-8"))

    stubs, _ = expected_stubs(root)
    targets = {re.sub(r"^https://[^/]+", "", target) for _, target in stubs.values()}
    docs_paths = sorted(targets.union(NORMAL_DOCS_PATHS))
    index_md_paths = [f"{path}index.md{query}" for path in sorted(targets) for query in ("", "?a=1")]

    for bot in SEARCH_ENGINE_BOTS:
        for path in docs_paths:
            if not is_allowed(groups, bot, path):
                errors.append(f"robots.txt blocks normal docs page {path} for {bot}")
        for path in index_md_paths:
            if is_allowed(groups, bot, path):
                errors.append(f"robots.txt fails to block {path} for {bot}")

    for bot in OPEN_BOTS:
        for path in docs_paths + index_md_paths:
            if not is_allowed(groups, bot, path):
                errors.append(f"robots.txt blocks {path} for open/AI crawler {bot}")

    if not sitemaps:
        errors.append("robots.txt has no Sitemap: lines")
    seen: set[str] = set()
    for sm in sitemaps:
        if not re.match(r"^https://geiserx\.github\.io/[^/\s]+/sitemap\.xml$", sm):
            errors.append(f"robots.txt has malformed Sitemap URL: {sm}")
        if sm in seen:
            errors.append(f"robots.txt has duplicate Sitemap URL: {sm}")
        seen.add(sm)

    return errors, sitemaps


def check_live(root: Path, sitemaps: list[str]) -> list[str]:
    errors: list[str] = []
    stubs, _ = expected_stubs(root)
    manifest = json.loads((root / "scripts" / "redirects.json").read_text(encoding="utf-8"))

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(NoRedirect())

    def fetch_status(url: str, method: str = "HEAD") -> tuple[str, int | str, str]:
        req = urllib.request.Request(url, method=method, headers={"User-Agent": "geiserx-site-check/1.0"})
        status: int | str = ""
        for _attempt in range(3):  # one dropped connection must not fail the weekly run
            try:
                with opener.open(req, timeout=20) as resp:
                    body = resp.read().decode("utf-8", "replace") if method == "GET" else ""
                    return url, resp.status, body
            except urllib.error.HTTPError as exc:
                status = exc.code
                if exc.code < 500:
                    break
            except Exception as exc:
                status = f"no answer ({exc})"
        return url, status, ""

    target_urls = sorted({target for _, target in stubs.values()})
    with ThreadPoolExecutor(max_workers=12) as pool:
        for url, status, _ in pool.map(lambda u: fetch_status(u, "HEAD"), target_urls):
            if status != 200:
                errors.append(f"Live target URL returned {status}: {url}")

        for url, status, body in pool.map(lambda u: fetch_status(u, "GET"), sitemaps):
            if status != 200:
                errors.append(f"Live Sitemap URL returned {status}: {url}")
            else:
                try:
                    ET.fromstring(body)
                except ET.ParseError as exc:
                    errors.append(f"Live Sitemap XML invalid ({exc}): {url}")

    # Verify none of the old repo names is a separate live GitHub Pages project site
    headers = {"User-Agent": "geiserx-site-check/1.0"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"

    for entry in manifest["renames"]:
        old_repo = entry["from"]
        new_repo = entry["to"]
        api_url = f"https://api.github.com/repos/GeiserX/{old_repo}"
        req = urllib.request.Request(api_url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                payload = json.loads(resp.read().decode("utf-8", "replace"))
                full_name = payload.get("full_name", "")
                if full_name.lower() != f"geiserx/{new_repo}".lower() and payload.get("has_pages"):
                    errors.append(
                        f"Old path {old_repo} would shadow live Pages repo {full_name}"
                    )
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                continue
            if exc.code == 403 and not token:
                print(f"Warning: GitHub API rate-limited while checking {old_repo} (set GITHUB_TOKEN)", file=sys.stderr)
            else:
                errors.append(f"GitHub API check for {old_repo} returned {exc.code}")
        except Exception as exc:
            errors.append(f"GitHub API check for {old_repo} failed: {exc}")

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify redirect stubs and robots.txt.")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Repository root directory.",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Run live HTTP checks against target URLs, sitemaps, and GitHub Pages repos.",
    )
    args = parser.parse_args()
    root = args.root.resolve()

    errors = check_stubs(root)
    robots_errors, sitemaps = check_robots(root)
    errors.extend(robots_errors)

    if args.live:
        errors.extend(check_live(root, sitemaps))

    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        print(f"FAILED with {len(errors)} error(s).", file=sys.stderr)
        return 1

    mode = "offline + live" if args.live else "offline"
    print(f"OK ({mode}): all stubs and robots.txt checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
