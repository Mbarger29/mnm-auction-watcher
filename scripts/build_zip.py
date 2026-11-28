"""Build dist/MnM-Auction-Watcher-v<version>.zip containing a versioned folder."""
import os
import re
import sys
import zipfile

FILES = ["mnm_auction_watcher.py", "auction_parser.py", "categories.py", "mnmdb.py", "items.json",
         "requirements.txt", "START.bat", "README.txt", "CHANGELOG.txt", "LICENSE-mnm-tools.txt"]

src = open("mnm_auction_watcher.py", encoding="utf-8").read()
version = re.search(r'APP_VERSION = "([^"]+)"', src).group(1)
if len(sys.argv) > 1 and sys.argv[1].lstrip("v") != version:
    sys.exit(f"Tag {sys.argv[1]} doesn't match APP_VERSION {version} in mnm_auction_watcher.py")
folder = f"MnM-Auction-Watcher-v{version}"
os.makedirs("dist", exist_ok=True)
out = os.path.join("dist", folder + ".zip")
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for f in FILES:
        z.write(f, f"{folder}/{f}")
print(out)
