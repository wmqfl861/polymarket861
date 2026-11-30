"""Check the installed worker's sandbox before it claims production jobs."""

import os
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from polymarket861 import research_workspace


def main():
    binary = shutil.which("codex")
    if not binary:
        raise SystemExit("Codex is missing from the research service PATH")
    private_data = Path(os.environ["PM861_DATA_DIR"]).resolve()
    project = Path(os.environ["PM861_RESEARCH_PROJECT"]).resolve()
    account = Path.home()
    auth = Path(os.environ["CODEX_HOME"]).resolve() if os.environ.get("CODEX_HOME") else None
    config = auth or account / ".codex"
    if not (config / "config.toml").is_file():
        raise SystemExit("Configured Codex endpoint is missing for the research account")
    environment = dict(os.environ)
    research_workspace._provider({"use_codex_config": True}, environment)
    with TemporaryDirectory(prefix="pm861-public-") as public_dir, TemporaryDirectory(
        prefix="pm861-private-sibling-"
    ) as private_dir:
        public = Path(public_dir).resolve()
        (public / "marker").write_bytes(b"permitted")
        private_marker = Path(private_dir).resolve() / "marker"
        private_marker.write_bytes(b"private")
        protected_files = [
            config / "config.toml",
            config / "auth.json",
            private_data / "runtime.sqlite3",
            project / "pyproject.toml",
        ]
        probes = [private_marker, *(path for path in protected_files if path.is_file())]
        options = research_workspace._profile_options(public, [private_data, account, auth, project])
        version, _ = research_workspace._preflight(
            binary, public, options, probes, environment, sys.stderr, 20
        )
    print(f"{version} research filesystem and network probe passed", flush=True)


if __name__ == "__main__":
    main()
