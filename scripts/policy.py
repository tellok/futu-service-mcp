"""Protect fixed image references and keep older releases off latest."""

import json
import os
import re
import subprocess
from base64 import b64decode
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from eligible import REPO, api
from version import RECORD, git, output, require


def promote(version, current, tags):
    selected = tuple(map(int, version.split(".")))
    return current == version and all(
        tuple(map(int, tag[1:].split("."))) <= selected
        for tag in tags
        if re.fullmatch(r"v\d+\.\d+\.\d+", tag)
    )


def digest(tag, token):
    request = Request(
        f"https://ghcr.io/v2/{REPO}/manifests/{tag}",
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json",
        },
    )
    try:
        with urlopen(request, timeout=30) as response:
            value = response.headers["Docker-Content-Digest"]
            require(
                value and re.fullmatch(r"sha256:[0-9a-f]{64}", value), "Invalid digest"
            )
            return value
    except HTTPError as error:
        if error.code != 404:
            raise
        return None


def reuse(image, version, source):
    with urlopen(
        f"https://ghcr.io/token?service=ghcr.io&scope=repository:{REPO}:pull",
        timeout=30,
    ) as response:
        token = json.load(response)["token"]
    existing = {digest(tag, token) for tag in (version, source)} - {None}
    if not existing:
        return False
    require(len(existing) == 1, "Conflicting version and commit images")
    ref = image + "@" + existing.pop()
    subprocess.run(["docker", "pull", "--platform", "linux/arm64", ref], check=True)
    (info,) = json.loads(subprocess.check_output(["docker", "image", "inspect", ref]))
    labels = info["Config"]["Labels"]
    require(
        info["Os"] == "linux"
        and info["Architecture"] == "arm64"
        and labels["org.opencontainers.image.revision"] == source
        and labels["org.opencontainers.image.version"] == version,
        "Image identity conflict",
    )
    subprocess.run(["docker", "tag", ref, image + ":" + version], check=True)
    return True


if __name__ == "__main__":
    version = json.loads(Path(RECORD).read_text())["version"]
    source, image = os.environ["SOURCE"], os.environ["IMAGE"]
    require(
        image == "ghcr.io/" + REPO and source == git("rev-parse", "HEAD"),
        "Unexpected target",
    )
    tags = git("tag", "--list", "v*").splitlines()
    if "v" + version in tags:
        require(
            git("rev-parse", f"refs/tags/v{version}^{{commit}}") == source,
            "Tag conflict",
        )
    current = json.loads(b64decode(api("contents/package.json?ref=main")["content"]))[
        "version"
    ]
    latest = promote(version, current, tags)
    output("reuse", str(reuse(image, version, source)).lower())
    output("latest", str(latest).lower())
    output("tags", json.dumps([version, source] + (["latest"] if latest else [])))
