"""Single private release unit. Generate and reproduce a Changesets version tree."""

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

PACKAGE = "futu-service-mcp"
RECORD = ".changeset/release.json"
CLI = Path("node_modules/.bin/changeset").absolute()
TEMP = Path(".release-tmp")


def git(*args, cwd="."):
    return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def output(key, value):
    line = f"{key}={value}"
    require("\n" not in line and "\r" not in line, "Invalid workflow output")
    if os.getenv("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            print(line, file=f)
    else:
        print(line)


def plan(root):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "plan.json"
        subprocess.run([CLI, "status", "--output", path], cwd=root, check=True)
        status = json.loads(path.read_text())
    if not status["releases"]:
        return None
    (release,) = status["releases"]
    old, new = release["oldVersion"], release["newVersion"]
    require(release["name"] == PACKAGE and old != new, "Expected one version bump")
    for version in [old, new]:
        require(
            re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", version),
            "Expected stable SemVer",
        )
    changes = sorted(release["changesets"])
    require(
        changes and all(re.fullmatch(r"[a-zA-Z0-9_-]+", id) for id in changes),
        "Invalid changesets",
    )
    return dict(
        base=git("rev-parse", "HEAD", cwd=root),
        package=PACKAGE,
        old=old,
        version=new,
        changesets=changes,
    )


def title(record):
    return f"release: version update {record['old']} -> {record['version']}"


def notes(root, record):
    version = record["version"]
    sections = re.split(r"^## ", (root / "CHANGELOG.md").read_text(), flags=re.M)
    (section,) = [s for s in sections if s.startswith(version + "\n")]
    parts = re.split(r"^### (Major|Minor|Patch) Changes\s*$", section, flags=re.M)
    require(len(parts) > 1, "No version notes")
    entries = dict(zip(parts[1::2], parts[2::2]))
    text = f"# {PACKAGE}: `{record['old']} -> {version}`\n"
    for level in ("Major", "Minor", "Patch"):
        if level in entries:
            text += f"\n## {level.lower()}\n\n{entries[level].strip()}\n"
    return text


def prepare(root):
    record = plan(root)
    require(record, "No pending release")
    subprocess.run([CLI, "version"], cwd=root, check=True)
    subprocess.run(
        # npm's pnpm launcher needs Bash's script fallback on Linux ARM64.
        ["bash", "-c", "pnpm install --lockfile-only --offline --ignore-scripts"],
        cwd=root,
        check=True,
    )
    require(
        json.loads((root / "package.json").read_text())["version"] == record["version"],
        "CLI version mismatch",
    )
    require(
        not any(
            (root / ".changeset" / (id + ".md")).exists() for id in record["changesets"]
        ),
        "Unconsumed changeset",
    )
    (root / RECORD).write_text(json.dumps(record, indent=2) + "\n")
    return record, notes(root, record)


def verify(sha, base):
    """Compare all tracked paths, including deletions, against isolated CLI output."""
    require(git("rev-parse", sha + "^1") == base, "Wrong first parent")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "source"
        git("worktree", "add", "--quiet", "--detach", str(root), base)
        try:
            record, body = prepare(root)
            git("add", "-A", cwd=root)
            require(
                git("write-tree", cwd=root) == git("rev-parse", sha + "^{tree}"),
                "Version tree mismatch",
            )
            return record, body
        finally:
            git("worktree", "remove", "--force", str(root))


if __name__ == "__main__":
    cmd = sys.argv[1]
    TEMP.mkdir(exist_ok=True)
    if cmd == "plan":
        record = plan(Path("."))
        output("ready", "true" if record else "false")
        if record:
            output("title", title(record))
    elif cmd == "prepare":
        record, body = prepare(Path("."))
        (TEMP / "body.md").write_text("尚未发布，合并后执行测试与交付。\n\n" + body)
    elif cmd == "verify":
        record, body = verify("HEAD", git("rev-parse", "HEAD^1"))
        if os.getenv("PR_TITLE"):
            require(
                os.environ["PR_TITLE"] == title(record), "Unexpected version PR title"
            )
        (TEMP / "notes.md").write_text(body)
        output("version", record["version"])
    else:
        raise SystemExit("Unknown version command")
