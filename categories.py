"""
Sorts items into the app's tabs: Crafting, Weapons, Armor, Accessories, Other,
plus a sub-type (Sword, Shield, Chest, Ring, Ore, ...).

Known items come from items.json (built from the community item database, which
has each item's equip slot). Anything not in that list - new items or OCR
misreads - is sorted by keywords in its name.
"""

import json
import os
import re

CATEGORIES = ["Crafting", "Weapons", "Armor", "Accessories", "Other"]

_WEAPON_WORDS = [
    ("Shield", r"shield|buckler|aegis|bulwark|targe"),
    ("Bow", r"\b(?:long|short|compound|recurve|war)?bow\b|crossbow"),
    ("Arrows & ammo", r"\barrows?\b|\bbolts?\b(?! of)|arrowheads?|\bquiver\b"),
    ("Staff", r"\bstaff\b|\bstaves\b|\bstave\b|\bquarterstaff\b|bo staff"),
    ("Sword", r"sword|scimitar|\bblade\b|sabre|saber|cutlass|katana|claymore|rapier|falchion|longblade|greatblade|flamberge|gladius"),
    ("Dagger", r"dagger|\bdirk\b|knife|stiletto|\bkris\b|\bshiv\b|kukri|poniard"),
    ("Axe", r"\baxe\b|hatchet|cleaver|battleaxe|greataxe|\bbardiche\b"),
    ("Mace & hammer", r"\bmace\b|morning ?star|\bflail\b|\bclub\b|warhammer|\bhammer\b|\bmaul\b|cudgel|scepter|sceptre|truncheon"),
    ("Spear & polearm", r"spear|\blance\b|\bpike\b|halberd|trident|glaive|polearm|partisan|javelin"),
    ("Fist", r"\bclaws?\b|knuckles?|\bfists?\b|cestus|handwraps"),
    ("Wand & off-hand", r"\bwand\b|\brod\b|\borb\b|\btome\b|\btotem\b|\bfetish\b|\bicon\b|\bidol\b"),
    ("Instrument", r"\bdrum\b|\bflute\b|\blute\b|\bhorn\b|\bmandolin\b|\bharp\b|\bpipes?\b|\blyre\b|\bfiddle\b"),
    ("Thrown", r"throwing|\bshuriken\b|\bdarts?\b|\bchakram\b"),
]
_ARMOR_WORDS = [
    ("Head", r"helm|helmet|\bcap\b|\bhood\b|coif|circlet|crown|\bhat\b|cowl|diadem|tiara|headband|veil"),
    ("Face", r"\bmask\b|visor"),
    ("Shoulders", r"shoulder|pauldron|spaulder|mantle|epaulet|amice"),
    ("Chest", r"chest|breastplate|cuirass|tunic|\brobe\b|vest|jerkin|hauberk|chainmail shirt|vestment|\bcoat\b|brigandine|doublet|surcoat"),
    ("Back", r"cloak|\bcape\b|shroud"),
    ("Arms", r"sleeves|vambrace|armguard"),
    ("Wrist", r"bracer|wristguard|wristband|\bcuff\b"),
    ("Hands", r"glove|gauntlet|mitt|handguard"),
    ("Waist", r"\bbelt\b|girdle|sash|\bcord\b"),
    ("Legs", r"legging|\bpants\b|greaves|leggings|tassets|kilt|trousers|breeches|legguard|chaps|skirt"),
    ("Feet", r"boots?|sandals?|shoes?|slippers|sabatons|treads|footwraps|moccasins|footwear|\bsteps\b"),
]
_ACCESSORY_WORDS = [
    ("Ring", r"\bring\b|\bband\b|signet"),
    ("Earring", r"earring|ear ?stud|\bstud\b|ear cuff"),
    ("Necklace", r"necklace|amulet|pendant|choker|torc|talisman|medallion|locket|\bcollar\b|rosary|beads|charm\b"),
    ("Bracelet", r"bracelet|bangle"),
]
_CRAFT_WORDS = [
    ("Ore", r"\bore\b|nugget"),
    ("Metal bars", r"\bbars?\b|ingot"),
    ("Scraps", r"scraps?\b"),
    ("Hides & pelts", r"\bhide\b|\bpelt\b|\bskin\b|\bfur\b|leather|rawhide|\bscales?\b"),
    ("Cloth & thread", r"\bsilk\b|\bcloth\b|thread|\bwool\b|cotton|linen|\bweave\b|yarn|twine"),
    ("Wood", r"\bwood\b|\blogs?\b|plank|lumber|timber|\bbranch\b"),
    ("Gems", r"ruby|sapphire|emerald|jasper|pearl|opal|amber|diamond|topaz|garnet|\bjade\b|onyx|amethyst|bloodstone|carnelian|agate|lapis|malachite|peridot|quartz|turquoise|hematite|\bflawed\b|\bchipped\b|\bgem\b"),
    ("Magic & enchanting", r"crystallized|\bmagic\b|essence|\bdust\b|\brune\b|arcane|\bmana\b|\bsoul\b"),
    ("Herbs & plants", r"\bherb|flower|\bleaf\b|leaves|\broot\b|\bmoss\b|petal|blossom|mushroom|\bcap\b|lichen|\bweed\b|thistle|bark\b"),
    ("Cooking", r"\bspice|\bsalt\b|flour|\bmeat\b|\bflesh\b|\begg|\bmilk\b|honey|sugar|yeast|\bfish\b"),
    ("Animal parts", r"\bbone|\bfang|\bclaw\b|\btooth\b|teeth|\beye\b|\bheart\b|\bwing|\bear\b|tail\b|silk gland|venom|\bhorn\b|chitin|mandible|carapace fragment"),
    ("Parts & components", r"fastener|rivet|\blinks?\b|\bwire\b|\bsheet\b|\bplate\b|\bstrap\b|\bhilt\b|\bpommel\b|\bhandle\b|\bvial\b|\bflask\b|\bmold\b|\bmould\b|\bpattern\b"),
]
_OTHER_WORDS = [
    ("Spells & scrolls", r"^spell[:\s]|^song[:\s]|scroll|recipe|\bbook\b|\bpage\b|tome of"),
    ("Food & drink", r"grilled|roasted|basted|\bfilet\b|fillet|\bonion\b|\bstew\b|\bbread\b|\bpie\b|\bstew\b|\bale\b|\bwine\b|\bwater\b|ration|jerky|\bmead\b|\bjuice\b|\bmeal\b|\bsoup\b|\bcake\b"),
    ("Bags", r"\bbag\b|backpack|satchel|\bsack\b|saddlebag|pouch|\bbox\b|\bchest$|quiver"),
    ("Potions", r"potion|elixir|tonic|draught|philter|salve|serum"),
    ("Furniture & housing", r"\bchair\b|\btable\b|\bcrate\b|storefront|\bbench\b|\bstool\b|\bshelf\b|\brug\b|\blamp\b|\bbarrel\b|\bbed\b|\bcabinet\b"),
    ("Notes & quest items", r"\bnote\b|\bletter\b|notice|notebook|\bjournal\b|\bcorpse of\b|\bkey\b|\bmap\b|\bdeed\b"),
]

_SLOT_ARMOR = {"HEAD": "Head", "FACE": "Face", "SHOULDERS": "Shoulders", "CHEST": "Chest", "BACK": "Back",
               "ARMS": "Arms", "WRIST": "Wrist", "HANDS": "Hands", "WAIST": "Waist", "LEGS": "Legs",
               "FEET": "Feet", "SHIRT": "Chest"}
_SLOT_ACC = {"NECK": "Necklace", "FINGER": "Ring", "EAR": "Earring"}


def _match(name, table):
    n = name.lower()
    for sub, rx in table:
        if re.search(rx, n):
            return sub
    return None


def classify(name, info=None):
    """(category, subtype) for an item. `info` is the item's database record, if known."""
    info = info or {}
    slots = set(str(info.get("slot") or "").upper().split())
    has_dmg = bool(info.get("dmg")) or bool(info.get("skill"))
    cats = {c.lower() for c in (info.get("categories") or [])}

    if slots & {"BAG", "BACKPACK", "SADDLEBAG", "BARDING", "RIGGING"} and not has_dmg:
        return "Other", "Bags"
    if info.get("instr") and slots & {"PRIMARY", "SECONDARY", "RANGE"} and not has_dmg:
        return "Weapons", _match(name, _WEAPON_WORDS) or "Instrument"
    if has_dmg or "AMMO" in slots:
        if "AMMO" in slots:
            return "Weapons", "Arrows & ammo"
        return "Weapons", _match(name, _WEAPON_WORDS) or "Other weapon"
    if slots & {"PRIMARY", "SECONDARY", "RANGE"} and not (slots & set(_SLOT_ACC)):
        if _match(name, _WEAPON_WORDS[:1]) or ("SECONDARY" in slots and info.get("ac")):
            return "Weapons", "Shield"
        return "Weapons", _match(name, _WEAPON_WORDS) or "Wand & off-hand"
    if "WRIST" in slots and re.search(r"bracelet|bangle", name, re.I):
        return "Accessories", "Bracelet"
    for s, sub in _SLOT_ACC.items():
        if s in slots:
            return "Accessories", sub
    for s, sub in _SLOT_ARMOR.items():
        if s in slots:  # the name wins when it clearly says the slot (the slot data has a few mistakes)
            return "Armor", _match(name, _ARMOR_WORDS) or sub

    # No equip slot (or unknown item): go by the name.
    if "herb" in cats or "foraged" in cats:
        return "Crafting", "Herbs & plants"
    if "food" in cats or "drink" in cats:
        return "Other", "Food & drink"
    if re.match(r"\s*enchant\s", name, re.I):
        return "Crafting", "Enchantments"
    other = _match(name, _OTHER_WORDS)
    if other:
        return "Other", other
    # No slot data (or unknown item): it might still be gear, so check gear words first.
    if True:
        for cat, table in (("Weapons", _WEAPON_WORDS), ("Accessories", _ACCESSORY_WORDS), ("Armor", _ARMOR_WORDS)):
            sub = _match(name, table)
            if sub:
                return cat, sub
    craft = _match(name, _CRAFT_WORDS)
    if craft or info.get("tradeskills") or "tradeskill ingredient" in cats:
        return "Crafting", craft or "Other materials"
    return "Other", "Misc"


class Catalog:
    """Item name lookup: normalized name -> (display name, category, subtype)."""

    def __init__(self, path=None):
        path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "items.json")
        self.items = {}
        try:
            with open(path, encoding="utf-8") as f:
                for name, (cat, sub) in json.load(f).items():
                    self.items[self.norm(name)] = (name, cat, sub)
        except (OSError, ValueError):
            pass
        self._cache = {}

    @staticmethod
    def norm(s):
        return re.sub(r"[^a-z0-9]+", " ", str(s).lower()).strip()

    def names(self):
        """normalized -> display name (what the parser uses to recognise item names)."""
        return {k: v[0] for k, v in self.items.items()}

    def category(self, name):
        hit = self.items.get(self.norm(name))
        if hit:
            return hit[1], hit[2]
        if name not in self._cache:
            self._cache[name] = classify(name)
        return self._cache[name]
