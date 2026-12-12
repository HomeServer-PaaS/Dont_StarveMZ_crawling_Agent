"""Update the crawler image identity in an existing GitOps overlay."""

import argparse
import re
from pathlib import Path

IMAGE = "ghcr.io/homeserver-paas/dont-starve-mz-crawling-agent"
TAG = re.compile(r"[0-9a-f]{7,40}\Z")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")


def update_overlay(overlay: Path, tag: str, digest: str) -> bool:
    if not TAG.fullmatch(tag) or not DIGEST.fullmatch(digest):
        raise ValueError("expected a source SHA tag and a sha256 image digest")

    deployment = overlay / "agent.yaml"
    manifest = overlay / "kustomization.yaml"
    if not deployment.is_file() or not manifest.is_file():
        raise ValueError("GitOps Agent Deployment and kustomization.yaml must already exist")

    deployment_text = deployment.read_text(encoding="utf-8")
    if len(re.findall(r"(?m)^kind:[ \t]*Deployment[ \t]*$", deployment_text)) != 1:
        raise ValueError("agent.yaml must contain exactly one Deployment")
    if len(re.findall(rf"(?m)^[ \t]*image:[ \t]*{re.escape(IMAGE)}[ \t]*$", deployment_text)) != 1:
        raise ValueError("Agent Deployment must use the expected untagged image name")

    text = manifest.read_text(encoding="utf-8")
    if len(re.findall(r"(?m)^[ \t]*- agent\.yaml[ \t]*$", text)) != 1:
        raise ValueError("agent.yaml must occur exactly once in overlay resources")

    entries = list(re.finditer(rf"(?m)^([ \t]*)- name:[ \t]*{re.escape(IMAGE)}[ \t]*$", text))
    if len(entries) != 1:
        raise ValueError("expected exactly one Agent image entry in overlay")
    match = entries[0]
    indent = match.group(1)
    next_entry = re.search(rf"(?m)^{re.escape(indent)}- name:", text[match.end() :])
    next_section = re.search(r"(?m)^\S[^\n]*:\s*(?:#.*)?$", text[match.end() :])
    boundaries = [m.start() for m in (next_entry, next_section) if m is not None]
    end = match.end() + (min(boundaries) if boundaries else len(text) - match.end())
    block = text[match.end() : end]
    tags = list(re.finditer(r"(?m)^[ \t]+newTag:[ \t]*[^\n]*$", block))
    digests = list(re.finditer(r"(?m)^[ \t]+digest:[ \t]*[^\n]*$", block))
    if len(tags) != 1 or len(digests) > 1:
        raise ValueError("Agent image entry must have one newTag and at most one digest")
    block = block[: tags[0].start()] + f"{indent}  newTag: {tag}" + block[tags[0].end() :]
    if digests:
        block, count = re.subn(
            r"(?m)^[ \t]+digest:[ \t]*[^\n]*$", f"{indent}  digest: {digest}", block
        )
        if count != 1:
            raise ValueError("expected exactly one Agent image digest")
    else:
        tag_line = re.search(r"(?m)^[ \t]+newTag:[ \t]*[^\n]*$", block)
        assert tag_line is not None
        block = block[: tag_line.end()] + f"\n{indent}  digest: {digest}" + block[tag_line.end() :]
    updated = text[: match.end()] + block + text[end:]
    if updated == text:
        return False
    manifest.write_text(updated, encoding="utf-8")
    return True


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--overlay", type=Path, required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--digest", required=True)
    args = parser.parse_args()
    update_overlay(args.overlay, args.tag, args.digest)


if __name__ == "__main__":
    main()
