"""Print the CHANGELOG.txt section for one version (used as the GitHub release notes)."""
import re
import sys

version = sys.argv[1].lstrip("v")
text = open("CHANGELOG.txt", encoding="utf-8").read().replace("\r", "")
m = re.search(rf"^{re.escape(version)}\s.*?$(.*?)(?=^\d+\.\d+\.\d+\s|\Z)", text, re.M | re.S)
if not m:
    sys.exit(f"No CHANGELOG.txt entry for {version} - add one before tagging.")
body = "\n".join(line[2:] if line.startswith("  ") else line for line in m.group(1).strip("\n").splitlines())
print(body.strip())
print("\n---\n**Install:** download `MnM-Auction-Watcher-v%s.zip` below, unzip it to its own folder and run `START.bat`. "
      "Your price history carries over automatically. To roll back, run an older version's folder." % version)
