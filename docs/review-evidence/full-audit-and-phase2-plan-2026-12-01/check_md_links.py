"""List relative Markdown links whose target file does not exist in the given tree."""
import re, sys, subprocess, json
from pathlib import Path
from urllib.parse import unquote

root = Path(sys.argv[1]).resolve()
files = subprocess.run(["git", "-C", str(root), "ls-files", "*.md"], capture_output=True, text=True, check=True).stdout.split("\n")
link = re.compile(r"(?<!\!)\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
broken, total, external = [], 0, 0
for name in filter(None, files):
    path = root / name
    text = path.read_text(encoding="utf-8", errors="replace")
    # drop fenced code blocks
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    for m in link.finditer(text):
        target = m.group(1)
        if re.match(r"^[a-z][a-z0-9+.-]*:", target) or target.startswith("#"):
            external += target.startswith("http")
            continue
        total += 1
        rel = unquote(target.split("#", 1)[0])
        if not rel:
            continue
        dest = (path.parent / rel).resolve()
        if not dest.exists():
            broken.append((name, target))
print(json.dumps({"markdown_files": len([f for f in files if f]), "relative_links": total, "external_links": external, "broken": len(broken)}))
for name, target in broken:
    print(name, "->", target)
