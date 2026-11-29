"""Does registering one more league in the market code table change the EPL recipe digests?

The eleven-league plan reuses polymarket861.market_provider for market discovery.  Its
normalized_markets function is inside the EPL recipe scope (recipe_identity._PRIMARY), and it reads
the module-level SPORT_MARKETS table.  This probe copies the source tree twice into a temporary
directory, adds one row ("por": ("0", "0")) to SPORT_MARKETS in the second copy and changes nothing
else, then computes the eight football recipe digests from each copy in a fresh interpreter, the same
way scripts/check_recipe_identity.py does.

Usage (an interpreter that has the repository's dependencies installed):
    python -I probe_recipe_digest_when_league_code_added.py --src REPO/src \
        > outputs/probe-recipe-digest-when-league-code-added.json

Nothing in the repository is modified.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CAPTURE = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
from polymarket861 import football, pipeline, store
out = {}
for family in pipeline.FAMILIES:
    primary = pipeline._build_recipe(family, football.DEFAULT_LINES)
    paired = pipeline._study_recipe(primary)
    out[family] = {"primary": store.digest(primary), "paired": store.digest(paired)}
print(json.dumps(out))
"""
OLD = '    "fl1": ("10195", "102070"),\n}'
NEW = '    "fl1": ("10195", "102070"),\n    "por": ("0", "0"),\n}'


def digests(src: Path) -> dict:
    done = subprocess.run([sys.executable, "-I", "-c", CAPTURE, str(src)], capture_output=True, text=True, check=True)
    return json.loads(done.stdout.strip().splitlines()[-1])


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--src", required=True, type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as scratch:
        ignore = shutil.ignore_patterns("__pycache__")
        unchanged = Path(scratch) / "unchanged"
        changed = Path(scratch) / "one_league_code_added"
        shutil.copytree(args.src, unchanged, ignore=ignore)
        shutil.copytree(args.src, changed, ignore=ignore)
        target = changed / "polymarket861" / "market_provider.py"
        text = target.read_text(encoding="utf-8")
        if text.count(OLD) != 1:
            raise SystemExit("SPORT_MARKETS no longer ends with the fl1 row; adjust OLD/NEW")
        target.write_text(text.replace(OLD, NEW), encoding="utf-8")
        before, after = digests(unchanged), digests(changed)
    changed_keys = sorted(f"{family}/{kind}" for family in before for kind in before[family]
                          if before[family][kind] != after[family][kind])
    json.dump({
        "edit": 'one row added to market_provider.SPORT_MARKETS: "por": ("0", "0")',
        "digests_first_12_hex": {
            "unchanged_source": {f: [v["primary"][:12], v["paired"][:12]] for f, v in before.items()},
            "one_league_code_added": {f: [v["primary"][:12], v["paired"][:12]] for f, v in after.items()},
        },
        "recipes_whose_digest_changed": changed_keys,
        "recipes_checked": sum(len(v) for v in before.values()),
    }, sys.stdout, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
