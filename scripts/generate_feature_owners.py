"""Resolve feature owners from first-add Git authors, without publishing identities.

The maintainer's email-to-employee policy lives only in local Git configuration.
The generated, ignored JavaScript contains display IDs and is bundled for offline use.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path


ASSET = Path("frontend/assets/feature-owners.generated.js")
NON_FEATURE_PAGES = {"dashboard.html", "settings.html"}


class OwnerGenerationError(RuntimeError):
    pass


def git(root: Path, *args: str, optional: bool = False) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True,
            encoding="utf-8", errors="replace", timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise OwnerGenerationError("Cannot read feature authors from Git") from exc
    if result.returncode and not (optional and result.returncode == 1):
        # Do not expose private Git configuration or author identities in logs.
        raise OwnerGenerationError(f"Git {args[0]} failed while resolving feature owners")
    return result.stdout.strip()


def owner_policy(root: Path) -> tuple[set[str], str, str]:
    emails = {
        email.strip().casefold() for email in
        git(root, "config", "--local", "--get-all", "hqyl.ownerPrimaryEmail", optional=True).splitlines()
        if email.strip()
    }
    primary = git(root, "config", "--local", "--get", "hqyl.ownerPrimaryId", optional=True)
    fallback = git(root, "config", "--local", "--get", "hqyl.ownerOtherId", optional=True)
    if not emails or not all(re.fullmatch(r"[A-Z][0-9]{4,8}", value) for value in (primary, fallback)):
        raise OwnerGenerationError(
            "Configure local Git hqyl.ownerPrimaryEmail, hqyl.ownerPrimaryId and "
            "hqyl.ownerOtherId before generating owner labels (see docs/feature-owners.md)"
        )
    return emails, primary, fallback


def collect_feature_owners(root: Path) -> dict:
    root = root.resolve()
    if Path(git(root, "rev-parse", "--show-toplevel")).resolve() != root:
        raise OwnerGenerationError("Feature ownership requires the standalone desktop Git repository")
    if git(root, "rev-parse", "--is-shallow-repository") != "false":
        raise OwnerGenerationError("Full Git history is required to identify the first feature author")
    emails, primary, fallback = owner_policy(root)
    # git mv may be staged but not committed when previewing or building locally.
    renamed = git(root, "diff", "--cached", "--name-status", "-z", "--find-renames", "--diff-filter=R", "HEAD").split("\0")
    staged_renames = {renamed[i + 2]: renamed[i + 1] for i in range(0, len(renamed) - 2, 3)}
    owners = {}
    for page in sorted((root / "frontend/pages").glob("*.html")):
        if page.name in NON_FEATURE_PAGES:
            continue
        relative = page.relative_to(root).as_posix()
        # Follow renames, but stop at a copy: copied templates start a new feature.
        # With --follow Git can report a new page as C rather than A, even when
        # the source still exists. Filtering only A would inherit its owner.
        # Use raw author email (%ae), never the committer or the latest editor.
        history_path = staged_renames.get(relative, relative)
        history = git(root, "log", "--follow", "--diff-filter=AC", "--max-count=1", "--format=%ae", "--", history_path)
        if history:
            email = history.splitlines()[0].strip().casefold()
        else:
            # New local pages have no first commit yet. Use this checkout's author;
            # the first committed author takes over on the next generation.
            email = git(root, "config", "--get", "user.email", optional=True).casefold()
            if not email:
                raise OwnerGenerationError("Set local Git user.email for newly added feature pages")
        owners[page.name] = primary if email in emails else fallback
    if not owners:
        raise OwnerGenerationError("No feature pages were found")
    return {"schema": 1, "revision": git(root, "rev-parse", "HEAD"), "owners": owners}


def generate_feature_owners(root: Path) -> dict:
    data = collect_feature_owners(root)
    target = root / ASSET
    content = "// Generated locally from first-add authors. Do not commit.\n"
    content += "window.HQYL_FEATURE_OWNERS = " + json.dumps(data, ensure_ascii=True, sort_keys=True) + ";\n"
    if target.exists() and target.read_text(encoding="utf-8") == content:
        return data
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=target.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(content)
        os.replace(temporary, target)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--check", action="store_true", help="Validate history and policy without writing the asset")
    args = parser.parse_args()
    try:
        data = collect_feature_owners(args.project_root) if args.check else generate_feature_owners(args.project_root)
    except (OwnerGenerationError, OSError) as exc:
        parser.exit(1, f"Feature owner generation failed: {exc}\n")
    counts = ", ".join(f"{employee}: {count}" for employee, count in sorted(Counter(data["owners"].values()).items()))
    print(f"Feature owners ready ({len(data['owners'])} pages; {counts})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
