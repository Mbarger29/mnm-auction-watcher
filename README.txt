MnM AUCTION WATCHER
===================
A personal price tracker for Monsters & Memories. It reads the /auction chat
off your own screen every few seconds (screenshot + text recognition), saves
every listing it sees, and shows you low / typical / high prices per item.

It is read-only: it never touches, reads or changes the game's files or memory.
It just looks at your screen, the same way you do.


ONE-TIME SETUP (Windows)
------------------------
1. Install Python 3:  https://www.python.org/downloads/
   IMPORTANT: on the first installer screen tick "Add python.exe to PATH".

2. Install Tesseract OCR (the text-reading engine):
   https://github.com/UB-Mannheim/tesseract/wiki
   Download the 64-bit installer and keep the default install folder.

3. Unzip this folder anywhere (e.g. Documents\MnM Auction Watcher).

4. Double-click START.bat. The first launch takes a minute to set up.


USING IT
--------
1. In the game, give the auction channel its own chat tab or window, make it
   as big as you comfortably can, and use a plain dark background if you can.
   Run the game in Windowed or Borderless Windowed mode (full screen can show
   up as a black capture).

2. Click "Select chat area" and drag a box around ONLY the chat text.

3. Click "Test capture". You'll see what the app read. If the text looks
   right, you're set. If it's garbage, try: a bigger chat font, a tighter box,
   or Settings -> turn off the black/white filter or change Upscale.

4. Click "Start watching" and play. The chat window has to stay visible on
   screen (it can be on a second monitor).

5. Browse the tabs:
   - Overview: pie chart of what's being sold (or wanted) by category -
     click a slice to see the types inside it - plus the most posted items.
   - Crafting / Weapons / Armor / Accessories / Other: everything for sale,
     with low / typical / high prices and who's selling. Use the Type box to
     narrow down (e.g. Weapons -> Shield, Armor -> Feet, Accessories -> Ring).
   - Buying (WTB): what people want and what they're offering, with buyers.
   - Watchlist: alerts when an item you want is posted (optionally only
     under your max price). Add one with "+ Add watch" or right-click any
     item -> "Watch this item...". Alerts need "Start watching" running.
   - Compare (MnMdb): your prices next to Trem's averages from mnm-db.com.
     ▲ = pricier on your server (good to sell there), ▼ = cheaper (good to
     buy). * means Trem has under 3 posts for it, so treat it as rough.
   - Live feed: what the last scan read, for checking the OCR.
   "Typical" is the median price. Prices are split into "each" and "stack"
   because people post both ways. Double-click any row to see every post
   behind the numbers and the player who made it.
   The "Show" box at the top sets the time range for every tab.
   Wiki: right-click any item -> "Open wiki page", Ctrl+click a row, or
   click the item's name in its detail window. It opens the community wiki
   (monstersandmemories.miraheze.org) in your browser - you can change the
   wiki address in Settings.


UPDATING / ROLLING BACK
----------------------
Each version comes as its own zip (e.g. MnM-Auction-Watcher-v1.4.0.zip).
Unzip it to its own folder and run its START.bat. Your price history and
settings are stored outside the app folder, so every version picks them up
automatically. To roll back, just run START.bat in an older version's
folder. See CHANGELOG.txt for what changed.


GOOD TO KNOW
------------
- The same player re-posting the same item at the same price within an hour
  only counts once, so spammers don't skew the numbers.
- Asking prices aren't sale prices. Use "Typical" as a ballpark.
- Items are sorted using the community item database (equip slot), or by
  keywords in the name for items it doesn't know.
- Orange item names weren't found in the item list - usually an OCR misread.
  You can delete bad entries from the item's detail window.
- Your data is saved in %APPDATA%\MnMAuctionWatcher (auctions.db) unless you
  pick another folder: Settings -> Database location -> Choose folder...
  (e.g. a folder on your SD card). It offers to copy your existing history
  over, and leaves the old copy in place as a backup.
- If the SD card isn't plugged in when you start the app, it asks you to
  insert it and click Retry. Cancel runs on a temporary database for that
  session only - your SD card folder stays saved for next time.
- Click "Stop watching" before pulling the SD card out.
- Use Export all to CSV (Live feed tab) to open your data in Excel.
- Item names list and the auction-parsing rules come from the open-source
  mnm-tools project (MIT license, see LICENSE-mnm-tools.txt).
