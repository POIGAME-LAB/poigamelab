"""Static contract for the [PR] registration box shown on guide pages."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_footer_loads_referral_box_only_on_guides():
    js = read("site-footer.js")
    assert "assets/guide-referrals.js" in js
    assert r"(-guide|\/township-lv\d+)" in js


def test_box_is_disclosed_and_uses_the_single_registry():
    js = read("assets/guide-referrals.js")
    assert "［PR］" in js
    assert "sponsored noopener noreferrer" in js
    assert "POIGAME_REFERRALS" in js
    assert "運営者が紹介特典を受け取ることがあります" in js
    # No invitation URL or code is duplicated here.
    assert not re.search(r"friend/reg|invite|register\?|join\?code", js)


def test_every_box_site_exists_in_the_registry():
    registry = read("site-referrals.js")
    for site in re.findall(r'site: "(\w+)"', read("assets/guide-referrals.js")):
        assert f"{site}: Object.freeze(" in registry
