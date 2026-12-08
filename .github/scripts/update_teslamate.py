#!/usr/bin/env python3
"""Bump agent932-teslamate to the newest upstream TeslaMate release.

Run from the repository root. If upstream has a newer stable release whose
teslamate and grafana images are on Docker Hub for amd64 and arm64, this edits
docker-compose.yml, umbrel-app.yml and README.md in place (images pinned by
digest, version, release notes), writes a pull request description to
--body-file and sets the `updated`, `version` and `previous` step outputs.
Otherwise it changes nothing. It never touches git; the workflow does that.
"""
import argparse
import json
import os
import re
import sys
import textwrap
import urllib.error
import urllib.request
from pathlib import Path

APP = Path("agent932-teslamate")
UPSTREAM = "teslamate-org/teslamate"
IMAGES = ("teslamate/teslamate", "teslamate/grafana")
ARCHES = {"amd64", "arm64"}
# Lines from upstream release notes a reviewer should read before merging.
FLAGGED = re.compile(
    r"breaking|migrat|postgres|environment variable|remov|deprecat|requires|note for",
    re.I,
)
ROUTINE = ("- fix", "- refactor", "- build", "- docs", "- chore", "- test", "- perf")
NOTES_LIMIT = 900


def get_json(url):
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        request.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def parse(tag):
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", tag)
    return tuple(int(part) for part in match.groups()) if match else None


def set_output(name, value):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a") as handle:
            handle.write(f"{name}={value}\n")


def image_digest(repo, version):
    """Multi-arch index digest of repo:version, or None if not published yet."""
    try:
        tag = get_json(f"https://hub.docker.com/v2/repositories/{repo}/tags/{version}")
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise
    arches = {image.get("architecture") for image in tag.get("images", [])}
    if not ARCHES <= arches:
        print(f"{repo}:{version} lacks {sorted(ARCHES - arches)}, waiting")
        return None
    return tag["digest"]


def sub_once(pattern, replacement, text, name):
    text, count = re.subn(pattern, replacement, text)
    if count != 1:
        sys.exit(f"expected exactly one match for {name}, found {count}")
    return text


def release_notes(version, body):
    intro = re.split(r"\n#{2,3} ", "\n" + body, maxsplit=1)[0]
    paragraphs = []
    for paragraph in re.split(r"\n\s*\n", intro):
        paragraph = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", paragraph)
        paragraph = " ".join(paragraph.replace("**", "").split())
        if not paragraph or "Enjoy!" in paragraph or "even better" in paragraph:
            continue
        paragraphs.append(paragraph)
    kept, size = [], 0
    for paragraph in paragraphs:
        if kept and size + len(paragraph) > NOTES_LIMIT:
            break
        kept.append(paragraph)
        size += len(paragraph)
    blocks = [f"Updates TeslaMate and its Grafana dashboards to {version}."] + kept
    blocks.append("Full release notes: https://github.com/teslamate-org/teslamate/releases")
    wrap = lambda text: textwrap.fill(
        text, width=80, initial_indent="  ", subsequent_indent="  ",
        break_long_words=False, break_on_hyphens=False,
    )
    return "releaseNotes: >-\n" + "\n\n\n".join(wrap(block) for block in blocks) + "\n\n"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--body-file", required=True)
    args = parser.parse_args()

    manifest = (APP / "umbrel-app.yml").read_text()
    current = re.search(r'^version: "([^"]+)"', manifest, re.M).group(1)

    latest = get_json(f"https://api.github.com/repos/{UPSTREAM}/releases/latest")
    version = latest["tag_name"].lstrip("v")
    if parse(version) is None:
        sys.exit(f"unexpected upstream tag {latest['tag_name']!r}")
    if parse(version) <= parse(current):
        print(f"up to date: {current} (upstream {version})")
        return

    digests = {repo: image_digest(repo, version) for repo in IMAGES}
    if not all(digests.values()):
        print(f"{version} released upstream but images are not ready, will retry")
        return

    compose = (APP / "docker-compose.yml").read_text()
    readme = (APP / "README.md").read_text()
    for repo, digest in digests.items():
        compose = sub_once(
            rf"({re.escape(repo)}:)[\w.\-]+@sha256:[0-9a-f]{{64}}",
            rf"\g<1>{version}@{digest}", compose, f"{repo} in docker-compose.yml")
        readme = sub_once(
            rf"({re.escape(repo)}:)\d+\.\d+\.\d+",
            rf"\g<1>{version}", readme, f"{repo} in README.md")
    manifest = sub_once(r'(?m)^version: "[^"]+"', f'version: "{version}"', manifest, "version")
    start, end = manifest.index("releaseNotes:"), manifest.index("developer:")
    manifest = manifest[:start] + release_notes(version, latest.get("body") or "") + manifest[end:]

    (APP / "docker-compose.yml").write_text(compose)
    (APP / "README.md").write_text(readme)
    (APP / "umbrel-app.yml").write_text(manifest)

    # Everything released since the current version, newest first.
    releases = [
        release for release in get_json(
            f"https://api.github.com/repos/{UPSTREAM}/releases?per_page=30")
        if not release["prerelease"] and not release["draft"]
        and parse(release["tag_name"])
        and parse(current) < parse(release["tag_name"]) <= parse(version)
    ]
    flagged = []
    for release in releases:
        for line in (release.get("body") or "").splitlines():
            if FLAGGED.search(line) and not line.lstrip().startswith(ROUTINE):
                flagged.append(f"- **{release['tag_name']}**: {line.strip()[:300]}")
    lines = [
        f"Automated bump of TeslaMate from {current} to {version}.",
        "",
        "Images are pinned to the multi-arch (amd64, arm64) index digests on Docker Hub:",
        "",
        *(f"- `{repo}:{version}@{digest}`" for repo, digest in digests.items()),
        "",
        "Releases included:",
        "",
        *(f"- [{release['tag_name']}]({release['html_url']})" for release in releases),
        "",
        "**Before merging:** the release notes in `umbrel-app.yml` are the opening "
        "paragraphs of the upstream notes, trimmed. Read them, and the lines "
        "below that mention breaking changes, migrations or removals.",
        "",
        *(flagged or ["_No flagged lines in the upstream notes._"]),
    ]
    Path(args.body_file).write_text("\n".join(lines) + "\n")

    set_output("updated", "true")
    set_output("version", version)
    set_output("previous", current)
    print(f"bumped {current} -> {version}")


if __name__ == "__main__":
    main()
