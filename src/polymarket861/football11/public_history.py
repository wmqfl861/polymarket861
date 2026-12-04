"""Load only the registered retrospective fixtures from public fixed releases."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from .. import shared_history_public as public


# Dataset/version and manifest digest are paired, so a later release cannot
# silently change the original retrospective inputs.
RELEASES = {
    "europe": (
        "peer-openfootball-eleven-europe", "source-a50a53548ac23adc675d",
        "d08c3f525156815f89c6e960a04285419cba51a2dd0e01014c52fa9753926055",
    ),
    "football.json": (
        "peer-openfootball-eleven-football-json", "source-8d66101a2f0c9aee7879",
        "3fb71640910f1a5e3b03e762f7ce8d4225af64e67eca8459ebafc7b07f3b3b18",
    ),
    "world": (
        "peer-openfootball-eleven-world", "source-b9439d3030fbe5b18c15",
        "4147fd09d9dbb6f51aee926ab97893f0277a9b84409354617bd42d115a61d7b4",
    ),
}


def _members(machine, repo, paths):
    dataset, version, digest = RELEASES[repo]
    calls = []
    _, files, published = public._release(machine, calls, dataset, version, digest)
    if not paths <= files.keys():
        raise ValueError("football11: a registered season is missing from the pinned public manifest")
    result, receipts = {}, []
    for path in sorted(paths):
        entry = files[path]
        body, verified = public._read_body(machine, entry, published, calls, dataset, version)
        result[(repo, path)] = body
        receipts.append({
            **verified,
            "bytes": len(body),
            "publisher_received_at": entry["publisher_received_at"],
            "source_published_at": entry["source_published_at"],
        })
    return result, {"dataset_id": dataset, "version": version, "manifest_sha256": digest, "files": receipts}


def load(selections):
    paths = defaultdict(set)
    for repo, template, seasons in selections:
        paths[repo].update(template.format(season=season) for season in seasons)
    bodies, releases = {}, []
    if paths:
        machine = public._machine()
        # Release reads are independent. Only in-memory, verified bytes enter
        # the original offline replay; an incomplete release fails the command.
        with ThreadPoolExecutor(max_workers=len(paths)) as pool:
            tasks = [pool.submit(_members, machine, repo, members) for repo, members in sorted(paths.items())]
            for task in tasks:
                content, receipt = task.result()
                bodies.update(content)
                releases.append(receipt)
    return bodies, {
        "kind": "registered_public_retrospective_scores",
        "clock_scope": "verified_receipt_at is this consumer read; unknown historical source clocks stay null",
        "releases": releases,
    }


def verified_archive(selections, archives, manifest_file):
    """Explicit offline recovery using the official Europe manifest and pinned Git blobs."""
    from ..shared_history import _by_path
    from .history import _git_body

    dataset, version, pin = RELEASES["europe"]
    envelope = public._json(manifest_file.read_bytes())
    raw = public._decode(envelope.get("manifest_b64"))
    if envelope.get("manifest_sha256") != pin or public._sha(raw) != pin:
        raise ValueError("unexpected Europe center manifest digest")
    manifest = public._json(raw)
    if (manifest.get("format"), manifest.get("dataset_id"), manifest.get("version")) != ("shared-history-v1", dataset, version):
        raise ValueError("unexpected Europe center manifest identity")
    files = _by_path(manifest)
    bodies, members = {}, []
    for repo, template, seasons in selections:
        if repo != "europe":
            raise ValueError("only registered Europe history is supported here")
        for season in seasons:
            path = template.format(season=season)
            member = files[path]
            body = _git_body(archives, repo, path)
            if len(body) != member["bytes"] or public._sha(body) != member["sha256"]:
                raise ValueError("pinned Git body differs from center member: " + path)
            bodies[(repo, path)] = body
            members.append(member)
    return bodies, {"kind": "pinned_git_verified_against_archived_center_manifest",
                    "clock_scope": "Local Git reconstruction. Manifest source clocks are preserved; this run makes no new center receipt.",
                    "releases": [{"dataset_id": dataset, "version": version, "manifest_sha256": pin,
                                  "files": members}]}
