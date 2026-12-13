"""Update the crawler image identity in a GitOps Deployment or CronJob overlay."""

import argparse
import re
from pathlib import Path

IMAGE = "ghcr.io/homeserver-paas/dont-starve-mz-crawling-agent"
TAG = re.compile(r"[0-9a-f]{7,40}\Z")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
_WORKLOADS = (("agent.yaml", "Deployment"), ("cronjob.yaml", "CronJob"))


def update_overlay(overlay: Path, tag: str, digest: str) -> bool:
    if not TAG.fullmatch(tag) or not DIGEST.fullmatch(digest):
        raise ValueError("expected a source SHA tag and a sha256 image digest")

    present_workloads = [
        (filename, kind) for filename, kind in _WORKLOADS if (overlay / filename).is_file()
    ]
    if len(present_workloads) != 1:
        raise ValueError("exactly one crawler Deployment or CronJob manifest must already exist")
    workload_file, workload_kind = present_workloads[0]

    workload = overlay / workload_file
    manifest = overlay / "kustomization.yaml"
    if not manifest.is_file():
        raise ValueError("GitOps workload and kustomization.yaml must already exist")

    workload_text = workload.read_text(encoding="utf-8")
    if len(re.findall(rf"(?m)^kind:[ \t]*{workload_kind}[ \t]*$", workload_text)) != 1:
        raise ValueError(f"{workload_file} must contain exactly one {workload_kind}")
    if len(re.findall(rf"(?m)^[ \t]*image:[ \t]*{re.escape(IMAGE)}[ \t]*$", workload_text)) != 1:
        raise ValueError("crawler workload must use the expected untagged image name")

    text = manifest.read_text(encoding="utf-8")
    if len(re.findall(rf"(?m)^[ \t]*- {re.escape(workload_file)}[ \t]*$", text)) != 1:
        raise ValueError(f"{workload_file} must occur exactly once in overlay resources")

    entries = list(re.finditer(rf"(?m)^([ \t]*)- name:[ \t]*{re.escape(IMAGE)}[ \t]*$", text))
    if len(entries) != 1:
        raise ValueError("expected exactly one crawler image entry in overlay")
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
        raise ValueError("crawler image entry must have one newTag and at most one digest")
    block = block[: tags[0].start()] + f"{indent}  newTag: {tag}" + block[tags[0].end() :]
    if digests:
        block, count = re.subn(
            r"(?m)^[ \t]+digest:[ \t]*[^\n]*$", f"{indent}  digest: {digest}", block
        )
        if count != 1:
            raise ValueError("expected exactly one crawler image digest")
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
