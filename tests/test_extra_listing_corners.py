import csv
import json

import pytest

from test_direct_offer_refresh_v1 import direct

MAIN = "https://www.warau.jp/list?c=1&page={page}"
EXTRA = "https://www.warau.jp/list?c=2&page={page}"


def page(*ids):
    return "<html><body>" + "".join(
        f'<a href="/contents/point/pointEntrance.php?point_id={i}">新作ゲーム{i}</a>' for i in ids
    ) + "</body></html>"


def run(tmp_path, monkeypatch, pages, extras=(EXTRA,)):
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    for name, rel in {
        "POLICY": "config/refresh_policy.json",
        "TARGETS": "config/game_targets.json",
        "SOURCES": "config/point_sources.json",
        "PUBLISHED": "data/published_offers.csv",
        "STATUS": "data/comparison_refresh_status.json",
        "LEGACY_STATUS": "data/refresh_status.json",
        "REVIEW": "data/comparison_review_queue.json",
        "NEW_GAME_QUEUE": "data/new_game_candidate_queue.json",
        "NEW_GAME_HISTORY": "data/new_game_candidate_history.json",
        "EXISTING_GAME_QUEUE": "data/existing_game_candidate_queue.json",
    }.items():
        monkeypatch.setattr(direct, name, tmp_path / rel)
    direct.POLICY.write_text(json.dumps({"comparisonSources": ["warau"], "minimumConfirmedSourcesForComparison": 1, "games": {}}), encoding="utf-8")
    direct.TARGETS.write_text(json.dumps({"games": []}), encoding="utf-8")
    direct.SOURCES.write_text(json.dumps({"sources": [{
        "id": "warau", "name": "ワラウ", "search_domains": ["www.warau.jp"],
        "direct_detail_url_hints": ["pointEntrance.php"],
        "new_game_discovery_enabled": True,
        "new_game_discovery_page_url_template": MAIN,
        "new_game_discovery_extra_page_url_templates": list(extras),
        "new_game_discovery_max_pages": 60,
        "new_game_discovery_candidate_limit": 5000,
    }]}), encoding="utf-8")
    with direct.PUBLISHED.open("w", encoding="utf-8", newline="") as handle:
        csv.DictWriter(handle, fieldnames=direct.FIELDS, lineterminator="\n").writeheader()
    calls = []

    def fetch(url, source, **kwargs):
        calls.append(url)
        value = pages(url)
        if value is None:
            raise OSError("down")
        return value, url

    monkeypatch.setattr(direct, "fetch_first_party", fetch)
    assert direct.main() == 0
    status = json.loads(direct.STATUS.read_text(encoding="utf-8"))
    results = []

    def find(node):
        if isinstance(node, dict):
            if node.get("source") == "warau" and "listingPagesAttempted" in node:
                results.append(node)
            node = list(node.values())
        if isinstance(node, list):
            for item in node:
                find(item)

    find(status)
    return calls, results[0]


def url(template, number):
    return template.format(page=number)


def test_each_corner_ends_on_its_own_empty_page(tmp_path, monkeypatch):
    content = {url(MAIN, 1): page(1), url(EXTRA, 1): page(2), url(EXTRA, 2): page(3)}
    calls, result = run(tmp_path, monkeypatch, lambda u: content.get(u, page()))
    assert calls == [url(MAIN, 1), url(MAIN, 2), url(EXTRA, 1), url(EXTRA, 2), url(EXTRA, 3)]
    assert result["candidateCount"] == 3
    assert result["scanComplete"] is True


@pytest.mark.parametrize("first_extra", [page(), page(1)])
def test_extra_corner_empty_or_echoed_first_page_is_incomplete(tmp_path, monkeypatch, first_extra):
    content = {url(MAIN, 1): page(1), url(EXTRA, 1): first_extra}
    _, result = run(tmp_path, monkeypatch, lambda u: content.get(u, page()))
    assert result["contentGuardFailed"] is True
    assert result["scanComplete"] is False


def test_corner_is_abandoned_after_three_consecutive_fetch_errors(tmp_path, monkeypatch):
    calls, result = run(tmp_path, monkeypatch, lambda u: None)
    assert len(calls) == 6
    assert result["fetchErrors"] == 6
    assert result["scanComplete"] is False
