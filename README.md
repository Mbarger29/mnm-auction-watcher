# MnM Auction Watcher

A personal price tracker for **Monsters & Memories**. It reads the `/auction` chat off your own screen (screenshot + OCR, read-only, never touches the game), saves every post, and shows low / typical / high prices per item, with tabs for Crafting, Weapons, Armor, Accessories, Other, WTB, an overview pie chart, a watchlist that alerts you when an item you want is posted, and a comparison against Trem prices from [MnMdb](https://mnm-db.com).

## Download

Grab the latest `MnM-Auction-Watcher-vX.Y.Z.zip` from **[Releases](../../releases)**, unzip it to its own folder and double-click `START.bat`. Full setup steps are in [README.txt](README.txt) (needs Python 3 and Tesseract OCR on Windows).

Your price history lives outside the app folder, so every version reads the same data and you can roll back by running an older version's folder. The app tells you when a new release is out.

## Releasing a new version

1. Bump `APP_VERSION` in `mnm_auction_watcher.py` and add an entry at the top of `CHANGELOG.txt`.
2. Commit and push to `main`.
3. GitHub Actions sees the new version, runs the tests, builds the zip, creates the `vX.Y.Z` tag and publishes the release with the changelog notes. Pushes that don't change the version don't release anything. You can also re-run it from the **Actions** tab.

## Credits

Item list and auction-parsing rules adapted from [mnm-tools](https://github.com/Boisteroux/mnm-tools) (MIT, see `LICENSE-mnm-tools.txt`). Trem prices from MnMdb.
