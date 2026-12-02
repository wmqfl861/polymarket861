"""Stage an offline paper-research release and switch its existing systemd consumers."""
import argparse
import base64
import configparser
from contextlib import contextmanager
from datetime import UTC, datetime
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import zipfile


PREFIX = Path("/usr/local/lib/polymarket861")
CHECKOUT = Path("/mnt/d/polymarket861")
DATA = CHECKOUT / ".local-deploy"
ETC = Path("/etc/systemd/system")
ENVFILE = Path("/etc/pm861-football-win-shadow.conf")
PAPER = Path("deploy/paper-automation")
FEED = Path("five-automation/recommendation-feed")
ACCOUNT = Path("paper-10000")
LOCAL = {FEED: ("discover.py", "fixture_forecasts.py", "espn_clubs.py", "paper_calibration.py", "build_calibration.py", "calibration.json"),
         ACCOUNT: ("account_engine.py", "football_odds_access.py", "football_candidate_policy.py", "monitor.py",
                   "watch-picks.py", "open-portfolio.py", "prepare-slate.py", "archive_slate_evidence.py")}
SHADOW = "pm861-football-win-shadow"
UNITS = {name: PAPER / "systemd/system" / name for name in (
    "pm861-decision-audit.service", "pm861-decision-review.service", "pm861-recommendation-feed.service",
    "pm861-paper-10000.service", "pm861-recommendation-feed.service.d/80-decision-audit.conf")}
UNITS.update({SHADOW + ext: Path("deploy/examples/football-win-shadow") / (SHADOW + ext)
              for ext in (".timer", ".service")})
OBSOLETE = {
    "pm861-decision-audit.service.d/75-football-observations.conf":
        "4bc35667933dd44e45b6dcec63b079d602bddcbedadf54938a5fa6fff498bf58",
    "polymarket861-five-forecast-watchdog.service.d/50-win-calibration.conf":
        "855b2f40ea85da4a83ccdd132e18fd39e2234c65140d7ec1829364dc91bc698c",
}
TIMERS = [name.removesuffix(".service") + ".timer" for name in UNITS
          if name.endswith(".service") and name != "pm861-decision-audit.service"]
SOURCES = ("deploy", "scripts", "reports/research", "src", "constraints/research.txt", "pyproject.toml", "README.md")
LOCK = PAPER / "release/linux-cp312-wheels.sha256"
ACTOR = "ubuntu"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def cmd(*args, capture=False, check=True, **kwargs):
    return subprocess.run(list(map(str, args)), stdout=subprocess.PIPE if capture else None, check=check, **kwargs)


def git(repo, *args):
    return cmd("/usr/sbin/runuser", "-u", ACTOR, "--", "git", "--no-replace-objects", "-C", repo, *args,
               capture=True).stdout


def secure(path):
    info = path.lstat()
    require(info.st_uid == 0 and (stat.S_ISLNK(info.st_mode) or not info.st_mode & 0o022),
            f"root ownership and write permissions required: {path}")


def rooted(directory):
    require(directory.is_absolute() and directory == directory.resolve(), f"expected a direct path: {directory}")
    for path in (*reversed(directory.parents), directory):
        secure(path)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def source_files(repo, sha):
    require(re.fullmatch("[0-9a-f]{40}", sha), "use a full lowercase commit id")
    require(git(repo, "rev-parse", "--verify", sha + "^{commit}").decode().strip() == sha, "commit id mismatch")
    output = git(repo, "ls-tree", "-rz", sha, "--", *SOURCES)
    objects = {}
    for entry in output.split(b"\0"):
        if not entry:
            continue
        header, name = entry.split(b"\t", 1)
        mode, kind, oid = header.decode().split()
        name = Path(name.decode())
        require(kind == "blob" and mode in {"100644", "100755"} and not name.is_absolute() and ".." not in name.parts,
                f"unsupported release entry: {name}")
        objects[name] = (mode, oid)
    return objects


def compare_blob(data, obj, path):
    require(hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest() == obj,  # Git object id
            f"commit content mismatch: {path}")


def extract(repo, sha, root, objects):
    remaining = dict(objects)
    with tarfile.open(fileobj=io.BytesIO(git(repo, "archive", sha, "--", *SOURCES))) as archive:
        for entry in archive:
            if entry.isdir():
                continue
            name = Path(entry.name)
            require(entry.isfile() and name in remaining, f"unexpected archive entry: {name}")
            mode, oid = remaining.pop(name)
            data = archive.extractfile(entry).read()
            compare_blob(data, oid, name)
            dest = root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            dest.chmod(0o755 if mode == "100755" else 0o644)
    require(not remaining, f"archive omitted {len(remaining)} tracked files")


def locked_wheels(release, cache, wheelhouse):
    wheelhouse.mkdir()
    for line in (release / LOCK).read_text().splitlines():
        checksum, name = line.split()
        require(Path(name).name == name and name.endswith(".whl"), "invalid wheel lock entry")
        # The offline cache is owned by the service user. Copy only bytes that match the published hash.
        with service_user():
            data = (cache / name).read_bytes()
        require(digest(data) == checksum, f"wheel hash mismatch: {name}")
        (wheelhouse / name).write_bytes(data)


def make_environment(release, cache, objects):
    python = Path("/usr/bin/python3.12")
    with tempfile.TemporaryDirectory(prefix="pm861-wheel-", dir="/var/tmp") as work:
        work = Path(work)
        work.chmod(0o755)
        wheelhouse = work / "verified"
        locked_wheels(release, cache, wheelhouse)
        build = work / "build"
        build.mkdir()
        nobody = pwd.getpwnam("nobody")
        os.chown(build, nobody.pw_uid, nobody.pw_gid)
        env = {"PATH": "/usr/bin:/bin", "HOME": str(build), "PIP_CONFIG_FILE": "/dev/null",
               "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_NO_CACHE_DIR": "1", "PYTHONNOUSERSITE": "1"}

        def unprivileged(*args):
            cmd("/usr/sbin/runuser", "-u", nobody.pw_name, "--", *args, cwd=build, env=env)

        unprivileged("cp", "-R", release / "src", release / "pyproject.toml", release / "README.md", ".")
        unprivileged(python, "-I", "-m", "venv", "tools")
        pip = (build / "tools/bin/python", "-I", "-m", "pip", "--isolated", "--no-cache-dir")
        unprivileged(*pip, "install", "--no-compile", "--no-index", "--find-links", wheelhouse, "setuptools", "wheel")
        unprivileged(*pip, "wheel", "--no-deps", "--no-index", "--no-build-isolation", "--wheel-dir", ".", ".")
        wheel, = build.glob("polymarket861-*.whl")
        # Do not let an unprivileged builder add import hooks, sibling packages or files to the root interpreter.
        with service_user(nobody):
            wheel_data = wheel.read_bytes()
        wheel = wheelhouse / wheel.name
        wheel.write_bytes(wheel_data)
        with zipfile.ZipFile(wheel) as package:
            expected = {str(k.relative_to("src")): v[1] for k, v in objects.items() if k.parts[0] == "src"}
            metadata = wheel.name.split("-py3-")[0] + ".dist-info"
            for item in package.namelist():
                path = Path(item)
                if path.parent == Path(metadata) and path.name in {
                    "METADATA", "WHEEL", "RECORD", "entry_points.txt", "top_level.txt"}:
                    continue
                require(item in expected, f"unexpected project wheel entry: {item}")
                compare_blob(package.read(item), expected.pop(item), item)
            require(not expected, "project wheel omitted tracked package files")
            scripts = configparser.ConfigParser(interpolation=None)
            scripts.read_string(package.read(metadata + "/entry_points.txt").decode())
            expected_scripts = tomllib.loads((release / "pyproject.toml").read_text())["project"]["scripts"]
            require(scripts.sections() == ["console_scripts"] and dict(scripts["console_scripts"]) == expected_scripts,
                    "wheel console entry points differ from the commit")
        cmd(python, "-I", "-m", "venv", release / "venv", env=env)
        pip = (release / "venv/bin/python", "-I", "-m", "pip", "--isolated", "--no-cache-dir")
        cmd(*pip, "install", "--no-compile", "--no-index", "--find-links", wheelhouse, "-c",
            release / "constraints/research.txt", wheel, env=env)
        cmd(*pip, "check", env=env)


@contextmanager
def service_user(user=None):
    """Access private or writable deployment directories only with the corresponding user's privileges."""
    if user is None:
        user = pwd.getpwnam(ACTOR)
    groups = os.getgroups()
    os.setgroups(os.getgrouplist(user.pw_name, user.pw_gid))
    os.setegid(user.pw_gid)
    os.seteuid(user.pw_uid)
    try:
        yield
    finally:
        os.seteuid(0)
        os.setegid(0)
        os.setgroups(groups)


def verify_stage(release, sha, objects):
    rooted(release)
    require((release / "RELEASE_COMMIT").read_text() == sha + "\n", "release marker mismatch")
    for path in release.rglob("*"):
        secure(path)
        if path.is_symlink() and not path.resolve(strict=True).is_relative_to(release):
            require(path.parent == release / "venv/bin" and path.resolve() == Path("/usr/bin/python3.12"),
                    f"external interpreter dependency: {path}")
            rooted(path.resolve())
    for name, (_, oid) in objects.items():
        compare_blob((release / name).read_bytes(), oid, name)
    python = release / "venv/bin/python"
    installed = Path(cmd(python, "-I", "-B", "-c",
                         "import pathlib,polymarket861; print(pathlib.Path(polymarket861.__file__).parent)",
                         capture=True).stdout.decode().strip())
    require(installed.is_relative_to(release / "venv"), "import resolved outside the release environment")
    expected = {k.relative_to("src/polymarket861") for k in objects if k.parts[:2] == ("src", "polymarket861")}
    actual = {p.relative_to(installed) for p in installed.rglob("*") if p.is_file() and "__pycache__" not in p.parts}
    require(actual == expected, "installed package file set differs from commit")
    for name in expected:
        compare_blob((installed / name).read_bytes(), objects[Path("src/polymarket861") / name][1], name)
    return len(expected)


def smoke(release, layout):
    # Import entry points with their deployed sibling search paths; never invoke a collector or open a position.
    probe = ("import pathlib,runpy,sys; p=pathlib.Path(sys.argv[1]); sys.path.insert(0,str(p.parent)); "
             "runpy.run_path(str(p),run_name='release_import_check'); import polymarket861; "
             "assert pathlib.Path(polymarket861.__file__).is_relative_to(pathlib.Path(sys.prefix).resolve())")
    env = {"PATH": "/usr/bin:/bin", "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}
    for entry in (FEED / "discover.py", ACCOUNT / "prepare-slate.py", ACCOUNT / "open-portfolio.py",
                  ACCOUNT / "watch-picks.py", ACCOUNT / "monitor.py"):
        cmd("/usr/sbin/runuser", "-u", ACTOR, "--", release / "venv/bin/python", "-I", "-B", "-c", probe,
            layout / entry, cwd="/", env=env)


def stage(prefix, repo, sha, cache):
    objects = source_files(repo, sha)
    releases = prefix / "releases"
    releases.mkdir(exist_ok=True)
    rooted(releases)
    release = releases / sha
    if not release.exists():
        release.mkdir()
        try:
            extract(repo, sha, release, objects)
            make_environment(release, cache, objects)
            (release / "RELEASE_COMMIT").write_text(sha + "\n")
            verify_stage(release, sha, objects)
            with tempfile.TemporaryDirectory(prefix="pm861-code-layout-", dir="/var/tmp") as directory:
                layout = Path(directory)
                layout.chmod(0o755)
                for name in local_files():
                    (layout / name).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(release / PAPER / name, layout / name)
                smoke(release, layout)
        except BaseException:
            shutil.rmtree(release)
            raise
    count = verify_stage(release, sha, objects)
    if prefix == PREFIX:
        env_for_current(release, prefix / "current")
    print(f"staged {sha}; {len(objects)} tracked files; {count} installed package files")


def atomic(path, data, mode):
    if data is None:
        path.unlink(missing_ok=True)
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(data)
            handle.flush()
            os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def point(prefix, target):
    current = prefix / "current"
    require(current.is_symlink() or not current.exists(), "current is not a release symlink")
    if target is None:
        current.unlink(missing_ok=True)
        return
    path = Path(target)
    path = (prefix / path).resolve(strict=True)
    require(path.parent == prefix / "releases", "unexpected release target")
    with tempfile.TemporaryDirectory(dir=prefix) as work:
        link = Path(work) / "next"
        link.symlink_to(target)
        os.replace(link, current)


def sysctl(*args, **kwargs):
    return cmd("systemctl", *args, **kwargs)


def prop(unit, key):
    return sysctl("show", unit, "-p", key, "--value", capture=True).stdout.decode().strip()


def local_files():
    return [base / name for base, names in LOCAL.items() for name in names]


def paths():
    return [*(DATA / name for name in local_files()), *(ETC / name for name in (*UNITS, *OBSOLETE)), ENVFILE]


def backed_up(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    require(stat.S_ISREG(info.st_mode), f"unexpected deployment file: {path}")
    return {"bytes": base64.b64encode(path.read_bytes()).decode(), "mode": stat.S_IMODE(info.st_mode)}


def env_for_current(release, current):
    values = {}
    for line in ENVFILE.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, value = line.split("=", 1)
        require(key not in values, "duplicate shadow setting")
        values[key] = value
    keep = {"SHADOW_STATE", "EPL_DATABASE", "DOMESTIC_ROOT", "SHADOW_PROFILE_SHA256"}
    require(keep <= values.keys() <= keep | {"PYTHONPATH", "SHADOW_PYTHON", "SHADOW_PROFILE"},
            "unexpected shadow configuration, inspect prior to activation")
    profile = Path("reports/research/five-league-win-profile.json")
    # The shadow DB registers store.digest(JSON), independently of the file's whitespace and key ordering.
    # Activation and verification checked the entire root-owned interpreter and wheel before reaching this point.
    pinned = cmd(release / "venv/bin/python", "-I", "-B", "-c",
                 "import json,sys; from polymarket861 import store; print(store.digest(json.load(sys.stdin.buffer)))",
                 capture=True, input=(release / profile).read_bytes(), cwd="/").stdout.decode().strip()
    require(pinned == values["SHADOW_PROFILE_SHA256"], "shadow profile changed")
    fields = {"SHADOW_PYTHON": str(current / "venv/bin/python"), "SHADOW_PROFILE": str(current / profile),
              **{key: values[key] for key in sorted(keep)}}
    return "".join(f"{key}={value}\n" for key, value in fields.items()).encode()


def check_tree(repo, sha):
    require(git(repo, "rev-parse", "HEAD").decode().strip() == sha, "production checkout differs from the release")
    require(not git(repo, "status", "--porcelain", "--untracked-files=no"), "production checkout has tracked changes")


def check_live(prefix, sha, objects):
    release = prefix / "releases" / sha
    check_tree(CHECKOUT, sha)
    require((prefix / "current").resolve(strict=True) == release, "current release link mismatch")
    count = verify_stage(release, sha, objects)
    with service_user():
        for name in local_files():
            path = DATA / name
            require(path.is_file() and not path.is_symlink(), f"expected a real local program file: {name}")
            compare_blob(path.read_bytes(), objects[PAPER / name][1], name)
    for name, source in UNITS.items():
        unit = ETC / name
        compare_blob(unit.read_bytes(), objects[source][1], source)
        if name.endswith(".service"):
            require(prop(name, "FragmentPath") == str(unit), f"unexpected unit source: {name}")
            command = re.search(r"^ExecStart=(.*)$", unit.read_text().replace("\\\n", " "), re.MULTILINE).group(1)
            loaded = re.search(r"argv\[\]=(.*?) ;", prop(name, "ExecStart"))
            require(loaded and loaded.group(1).split() == command.split(), f"effective command differs: {name}")
            env = prop(name, "Environment").split()
            require(not any(s.startswith(("PYTHONPATH=", "PYTHONHOME=")) for s in env), f"import override: {name}")
    require(all(not (ETC / name).exists() for name in OBSOLETE), "obsolete override remains")
    require(ENVFILE.read_bytes() == env_for_current(release, prefix / "current"), "shadow load path differs")
    smoke(release, DATA)
    package = release / "venv/lib/python3.12/site-packages/polymarket861"
    entries = {"decision_scan": release / PAPER / "research/scan.py", "shadow": package / "football_win_shadow.py",
               "recommendation": DATA / FEED / "discover.py", "open": DATA / ACCOUNT / "open-portfolio.py",
               "watch": DATA / ACCOUNT / "watch-picks.py", "daily": release / "scripts/replay_pregame_decisions.py"}
    roles = {"checkout": {"commit": sha, "git_tree": git(CHECKOUT, "rev-parse", "HEAD^{tree}").decode().strip()}}
    with service_user():
        for role, path in entries.items():
            roles[role] = {"path": str(path), "sha256": digest(path.read_bytes())}
    print(json.dumps({"commit": sha, "package_files": count, "local_code_files": len(local_files()), "roles": roles}))


def previous_timers():
    return {name: {"active": prop(name, "ActiveState") == "active",
                   "enabled": sysctl("is-enabled", "--quiet", name, check=False).returncode == 0} for name in TIMERS}


def pause(timers):
    for name in timers:
        if prop(name, "ActiveState") == "active":
            sysctl("stop", name)


def drain():
    services = {name for name in UNITS if name.endswith(".service")}
    limit = time.monotonic() + 9 * 60
    idle_checks = 0
    while idle_checks < 2:
        # A finishing recommendation queues the audit via OnSuccess/OnFailure. Include systemd's pending jobs.
        pending = sysctl("list-jobs", "--no-legend", "--no-pager", "--plain", "--full", capture=True).stdout.decode()
        queued = any(len(fields) >= 2 and fields[1] in services for fields in map(str.split, pending.splitlines()))
        running = any(prop(name, "ActiveState") not in {"inactive", "failed"} for name in services)
        idle_checks = 0 if queued or running else idle_checks + 1
        require(time.monotonic() < limit, "timed out waiting for existing invocations")
        if idle_checks < 2:
            time.sleep(2)


def resume(timers, *, shadow=False):
    for name, state in timers.items():
        if shadow and name == SHADOW + ".timer":
            sysctl("enable", "--now", name)
        elif state["active"]:
            sysctl("start", name)


def ledger(release):
    cmd("/usr/sbin/runuser", "-u", ACTOR, "--", release / "venv/bin/python", "-I", "-B",
        release / PAPER / ACCOUNT / "check_account_upgrade.py", "--account-dir", DATA / ACCOUNT)


def restore(prefix, backup):
    record = json.loads((backup / "previous.json").read_bytes())
    require(set(record["files"]) == {str(p) for p in paths()} and set(record["timers"]) == set(TIMERS),
            "backup differs from the deployment allowlist")
    current = prefix / "current"
    target = os.readlink(current) if current.is_symlink() else None
    require(target in {record["current"], record["target"]}, "another release is active; use its rollback receipt first")
    pause(record["timers"])
    # During rollback, let existing jobs exit before reverting the release and its local scripts.
    drain()
    if not record["timers"][SHADOW + ".timer"]["enabled"] and (ETC / (SHADOW + ".timer")).exists():
        sysctl("disable", SHADOW + ".timer")
    for path in paths():
        old = record["files"][str(path)]
        data, mode = (base64.b64decode(old["bytes"]), old["mode"]) if old is not None else (None, 0)
        if path.is_relative_to(DATA):
            with service_user():
                atomic(path, data, mode)
        else:
            atomic(path, data, mode)
    point(prefix, record["current"])
    sysctl("daemon-reload")
    resume(record["timers"])
    print(f"restored release and timers from {backup}; production checkout is managed by git")


def activate(prefix, sha, objects):
    release = prefix / "releases" / sha
    check_tree(CHECKOUT, sha)
    verify_stage(release, sha, objects)
    current = prefix / "current"
    require(current.is_symlink() or not current.exists(), "current is not a release symlink")
    previous = os.readlink(current) if current.is_symlink() else None
    require(previous is None or current.resolve(strict=True).parent == prefix / "releases", "unexpected previous link")
    if current.resolve() == release:
        check_live(prefix, sha, objects)
        return
    config = env_for_current(release, current)
    for name, checksum in OBSOLETE.items():
        path = ETC / name
        require(not path.exists() or digest(path.read_bytes()) == checksum, f"changed local override: {name}")
    records = {}
    for path in paths():
        if path.is_relative_to(DATA):
            with service_user():
                records[str(path)] = backed_up(path)
        else:
            records[str(path)] = backed_up(path)
    timers = previous_timers()
    backup = prefix / "backups" / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    backup.mkdir(parents=True, mode=0o700)
    record = {"current": previous, "target": str(release), "timers": timers, "files": records}
    atomic(backup / "previous.json", json.dumps(record).encode(), 0o600)
    print(f"rollback receipt {backup}", flush=True)
    try:
        pause(timers)
        for name in OBSOLETE:
            (ETC / name).unlink(missing_ok=True)
        sysctl("daemon-reload")
        drain()
        ledger(release)
        for name in local_files():
            data = (release / PAPER / name).read_bytes()
            with service_user():
                atomic(DATA / name, data, 0o644)
        for name, source in UNITS.items():
            (ETC / name).parent.mkdir(exist_ok=True)
            atomic(ETC / name, (release / source).read_bytes(), 0o644)
        atomic(ENVFILE, config, 0o644)
        point(prefix, release)
        sysctl("daemon-reload")
        check_live(prefix, sha, objects)
        ledger(release)
        resume(timers, shadow=True)
        require(prop(SHADOW + ".timer", "ActiveState") == "active", "independent shadow timer unavailable")
    except BaseException:
        restore(prefix, backup)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=CHECKOUT)
    parser.add_argument("--prefix", type=Path, default=PREFIX, help="isolated staging prefix under a root-owned path")
    sub = parser.add_subparsers(dest="operation", required=True)
    for name in ("stage", "verify-stage", "activate", "verify"):
        command = sub.add_parser(name)
        command.add_argument("sha")
        if name == "stage":
            command.add_argument("wheelhouse", type=Path)
    sub.add_parser("rollback").add_argument("receipt", help="timestamp directory name printed at activation")
    args = parser.parse_args()
    require(os.getuid() == 0, "run with sudo")
    require(args.prefix == PREFIX or args.operation in {"stage", "verify-stage"}, "custom prefix is for staging only")
    os.umask(0o022)
    rooted(args.prefix.parent)
    args.prefix.mkdir(exist_ok=True)
    rooted(args.prefix)
    with (args.prefix / "install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.operation == "stage":
            stage(args.prefix, args.repo, args.sha, args.wheelhouse.resolve())
        elif args.operation == "rollback":
            require(re.fullmatch(r"\d{8}T\d{12}Z", args.receipt), "expected a rollback receipt timestamp")
            restore(args.prefix, args.prefix / "backups" / args.receipt)
        else:
            objects = source_files(args.repo, args.sha)
            if args.operation == "verify-stage":
                print("verified package files:", verify_stage(args.prefix / "releases" / args.sha, args.sha, objects))
            elif args.operation == "activate":
                activate(args.prefix, args.sha, objects)
            else:
                check_live(args.prefix, args.sha, objects)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, subprocess.CalledProcessError, ValueError) as exc:
        sys.exit(str(exc))
