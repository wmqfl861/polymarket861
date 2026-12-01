# Local paper research release

The Linux deployment uses CPython 3.12. The staging command reads the selected Git commit, verifies the offline wheels, builds the project wheel as an unprivileged user and installs it non-editably. Each release has a root-owned `RELEASE_COMMIT` and a private virtual environment under `/usr/local/lib/polymarket861/releases/<full-commit>`.

Run from the reviewed checkout with its integrated CI result. Set `release_sha` to the full commit shown on that result. Set `wheelhouse` to the directory containing the files named in `linux-cp312-wheels.sha256`. Use a clean production checkout and retain its previous commit in the deployment receipt.

```sh
set -eu
release_tool=deploy/paper-automation/release/install.py
previous_checkout=$(git -C /mnt/d/polymarket861 rev-parse HEAD)
installer=$(mktemp)
trap 'rm -f "$installer"' EXIT
git show "${release_sha}:${release_tool}" > "$installer"
sudo install -d -o root -g root -m 0755 /usr/local/lib/polymarket861
sudo install -o root -g root -m 0755 "$installer" /usr/local/lib/polymarket861/paper-release.py
sudo /usr/bin/python3.12 -I /usr/local/lib/polymarket861/paper-release.py --repo "$PWD" stage "$release_sha" "$wheelhouse"
sudo /usr/bin/python3.12 -I /usr/local/lib/polymarket861/paper-release.py --repo "$PWD" verify-stage "$release_sha"
git -C /mnt/d/polymarket861 merge --ff-only "$release_sha"
sudo /usr/bin/python3.12 -I /usr/local/lib/polymarket861/paper-release.py --repo "$PWD" activate "$release_sha"
sudo /usr/bin/python3.12 -I /usr/local/lib/polymarket861/paper-release.py --repo "$PWD" verify "$release_sha"
```

An isolated staging exercise can pass `--prefix /usr/local/lib/pm861-paper-staging-check` before `stage` and `verify-stage`. The operator's Git remote and push credentials are unnecessary during installation. Refresh dependency hashes from the corresponding published PyPI wheel when updating the wheel lock.

Activation saves a root-only receipt with the previous symlink, allowlisted files, modes and timer states. It suspends the three paper research timers, removes two recognized legacy overrides, waits for active invocations to finish, and replays the six original paper positions on a private copy before replacing any account program. The same replay runs again after all seven load paths pass verification. A single independent minute timer drives win-shadow collection. The live feed, ledger, evidence, SQLite data and local delivery configuration stay in their existing data directories.

For a later rollback, use the timestamp printed by activation. Backups include the old programs even for the first migration from an unversioned local installation. Verify the saved Git commit before restoring the checkout to it.

```sh
sudo /usr/bin/python3.12 -I /usr/local/lib/polymarket861/paper-release.py rollback "$receipt_timestamp"
git -C /mnt/d/polymarket861 switch --detach "$previous_checkout"
```

After a switch, record the service and timer readbacks, the first naturally archived scan's code commit, the first shadow receipt, the daily summary and the replay's cash and position counts in the handoff. Keep personal delivery drop-ins on the machine.
