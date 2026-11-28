"""Quick checks run before every release."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import auction_parser as ap  # noqa: E402
import categories  # noqa: E402


def test_parser():
    items = ap.load_items()
    got = ap.parse_text('Bob auctions, "WTS [Copper Ore] 4s stack, [Wood] 5s stack"\n'
                        'Kal auctions, "WTB [Bronze Bar] 2s ea"', items)
    assert [(l["intent"], l["item"], l["price"], l["per_stack"]) for l in got] == [
        ("sell", "Copper Ore", 400, True), ("sell", "Wood", 500, True), ("buy", "Bronze Bar", 200, False)]


def test_categories():
    c = categories.Catalog()
    assert c.category("Copper Ore")[0] == "Crafting"
    assert c.category("Spiked Kite Shield") == ("Weapons", "Shield")
    assert c.category("Silver Ruby Ring") == ("Accessories", "Ring")


if __name__ == "__main__":
    test_parser()
    test_categories()
    print("all tests passed")
