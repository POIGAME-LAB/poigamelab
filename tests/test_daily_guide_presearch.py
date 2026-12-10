"""Stage A2 (player-record pre-search): ordering only. It must never mark an offer verified, never accept malformed
results, never re-search inside the cooldown and never let held games jump the queue without records."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_daily_selection as chk  # noqa: E402
import daily_guide_candidates as cand  # noqa: E402
import daily_guide_triage as tri  # noqa: E402

DATE = "2026-12-10"
MOPPY = "https://pc.moppy.jp/ad/detail.php?s_id={}"


def _cand(game, order, n, **extra):
    row = {"source": "moppy", "url": MOPPY.format(n), "titleHint": f"{game}（レベル100クリア）_iOS 新規アプリインストール後、30日以内にレベル100クリア 300P",
           "classification": "likely_game", "isNewToday": True}
    return {"game": game, "key": cand.norm_key(game), "order": order, "rows": [row], "sources": ["moppy"], "kindHints": [cand.kind_hint(row["titleHint"])],
            "osHints": [], "likelyGame": True, "listingRewardHintYen": 300, "newToday": True, **extra}


def _root(tmp_path, cands, presearch=None, log=None):
    d = tmp_path / "research" / "daily-guides" / DATE
    d.mkdir(parents=True)
    (tmp_path / "research" / "daily-guides" / "aliases.json").write_text(json.dumps({"aliases": {}}), encoding="utf-8")
    (d / "candidates.json").write_text(json.dumps({"status": "ok", "productionDate": DATE, "candidates": cands,
                                                   "inputs": {"monitor": {"checkedAt": "2026-12-09T22:00:00+00:00"}}}, ensure_ascii=False), encoding="utf-8")
    if presearch is not None:
        (d / "presearch.json").write_text(json.dumps({"results": presearch}, ensure_ascii=False), encoding="utf-8")
    if log is not None:
        (tmp_path / tri.RECORD_LOG).write_text(json.dumps({"schemaVersion": 1, "games": log}, ensure_ascii=False), encoding="utf-8")
    return tmp_path


def _res(game, found, indep, queries=("q",)):
    return {"game": game, "queries": list(queries), "recordsFound": found, "independentPlayers": indep}


def _order(out):
    return [i["game"] for i in out["items"]]


def test_games_with_records_come_first_and_games_searched_with_none_come_last(tmp_path):
    cands = [_cand("Aaa Game", 1, 1), _cand("Bbb Game", 2, 2), _cand("Ccc Game", 3, 3)]
    root = _root(tmp_path, cands, [_res("Aaa Game", 0, 0), _res("Ccc Game", 4, 3)])
    assert _order(tri.build(DATE, root)) == ["Ccc Game", "Bbb Game", "Aaa Game"]


def test_presearch_never_changes_the_verdict_or_game_status(tmp_path):
    root = _root(tmp_path, [_cand("Ccc Game", 1, 3)], [_res("Ccc Game", 9, 9)])
    item = tri.build(DATE, root)["items"][0]
    assert item["verdict"] == "offer_not_probed" and item["gameStatus"] == "likely_game" and item["identityCheckRequired"] is True
    assert item["recordPresearch"]["from"] == "today" and "ordering signal only" in item["recordPresearch"]["note"]


def test_malformed_results_are_rejected_not_guessed(tmp_path):
    bad = [_res("Aaa Game", 2, 3), {"game": "Bbb Game", "queries": [], "recordsFound": 5, "independentPlayers": 2},
           {"game": "Ccc Game", "queries": ["q"], "recordsFound": "5", "independentPlayers": 2}, _res("Ddd Game", True, 0)]
    cands = [_cand(n, i, i) for i, n in enumerate(["Aaa Game", "Bbb Game", "Ccc Game", "Ddd Game"], 1)]
    out = tri.build(DATE, _root(tmp_path, cands, bad))
    assert out["presearch"]["games"] == 0 and len(out["presearch"]["rejected"]) == 4
    assert all("recordPresearch" not in i for i in out["items"])


def test_a_held_game_stays_at_the_back_unless_it_has_new_records(tmp_path):
    held = {"game": "x", "date": "2026-11-22", "reason": "r"}
    cands = [_cand("Aaa Game", 1, 1, previouslyHeld=held), _cand("Bbb Game", 2, 2), _cand("Ccc Game", 3, 3, previouslyHeld=held)]
    root = _root(tmp_path, cands, [_res("Ccc Game", 3, 2)])
    probed = tri.build(DATE, root, do_probe=True, probe_limit=1, fetcher=lambda u: (404, b""), delay=0, lookup=False)
    assert [i["game"] for i in probed["items"] if i["verdict"] != "offer_not_probed"] == ["Ccc Game"]


def test_log_entries_inside_the_cooldown_count_and_older_ones_are_ignored(tmp_path):
    log = {cand.norm_key("Aaa Game"): {"game": "Aaa Game", "lastSearchedAt": "2026-12-05", "recordsFound": 3, "independentPlayers": 2, "queries": ["q"]},
           cand.norm_key("Bbb Game"): {"game": "Bbb Game", "lastSearchedAt": "2026-11-01", "recordsFound": 3, "independentPlayers": 2, "queries": ["q"]}}
    cands = [_cand("Aaa Game", 2, 1), _cand("Bbb Game", 1, 2)]
    out = tri.build(DATE, _root(tmp_path, cands, log=log))
    by = {i["game"]: i for i in out["items"]}
    assert by["Aaa Game"]["recordPresearch"]["from"] == "log" and "recordPresearch" not in by["Bbb Game"]


def test_queue_skips_games_searched_inside_the_cooldown_and_is_capped(tmp_path):
    log = {cand.norm_key("Aaa Game"): {"game": "Aaa Game", "lastSearchedAt": "2026-12-09", "recordsFound": 0, "independentPlayers": 0, "queries": ["q"]}}
    cands = [_cand(n, i, i) for i, n in enumerate(["Aaa Game", "Bbb Game", "Ccc Game"], 1)]
    q = tri.presearch_queue(DATE, _root(tmp_path, cands, log=log), limit=1)
    assert [g["game"] for g in q["games"]] == ["Bbb Game"] and q["skippedWithinCooldown"] == 1
    assert len(tri.presearch_queue(DATE, tmp_path, limit=10_000)["games"]) <= tri.MAX_PRESEARCH_LIMIT


def test_update_log_merges_without_dropping_other_games_and_is_idempotent(tmp_path):
    other = {cand.norm_key("Zzz Game"): {"game": "Zzz Game", "lastSearchedAt": "2026-12-01", "recordsFound": 1, "independentPlayers": 1, "queries": ["q"]}}
    root = _root(tmp_path, [_cand("Aaa Game", 1, 1)], [_res("Aaa Game", 2, 2), {"game": "bad"}], log=other)
    first = tri.update_record_log(DATE, root)
    log = json.loads((root / tri.RECORD_LOG).read_text(encoding="utf-8"))["games"]
    assert first["merged"] == 1 and len(first["rejected"]) == 1 and set(log) == {cand.norm_key("Aaa Game"), cand.norm_key("Zzz Game")}
    tri.update_record_log(DATE, root)
    assert json.loads((root / tri.RECORD_LOG).read_text(encoding="utf-8"))["games"] == log


def test_without_presearch_the_order_and_budget_are_unchanged(tmp_path):
    out = tri.build(DATE, _root(tmp_path, [_cand("Aaa Game", 1, 1), _cand("Bbb Game", 2, 2)]))
    assert out["presearch"] == {"games": 0, "withRecords": 0, "rejected": []} and all("preRecords" not in i["scoreParts"] for i in out["items"])


def _batch(tmp_path, presearch, verified=12):
    b = tmp_path / "2026-12-10"
    b.mkdir()
    decisions = [{"game": f"s{i}", "decision": "held", "reason": "r", "playerSearch": {"queries": ["q"], "recordsFound": 1, "independentPlayers": 1}} for i in range(10)]
    (b / "selection.json").write_text(json.dumps({"decisions": decisions}), encoding="utf-8")
    items = [{"game": f"g{i}", "verdict": "offer_verified", "bucket": "game_candidate"} for i in range(verified)]
    items += [{"game": f"s{i}", "verdict": "offer_verified", "bucket": "game_candidate"} for i in range(10)]
    (b / "triage.json").write_text(json.dumps({"items": items}), encoding="utf-8")
    if presearch is not None:
        (b / "presearch.json").write_text(json.dumps({"results": presearch}), encoding="utf-8")
    return b


def test_presearched_verified_games_count_as_examined_but_not_toward_the_minimum(tmp_path):
    pre = [_res(f"g{i}", 0, 0) for i in range(12)]
    assert chk.problems(_batch(tmp_path, pre)) == []
    other = tmp_path / "o"
    other.mkdir()
    assert chk.problems(_batch(other, None)) == ["candidates_left_unexamined:12"]


def test_presearch_entries_without_queries_do_not_account_for_a_game(tmp_path):
    pre = [{"game": f"g{i}", "queries": [], "recordsFound": 0, "independentPlayers": 0} for i in range(12)]
    assert chk.problems(_batch(tmp_path, pre)) == ["candidates_left_unexamined:12"]


# ---------------------------------------------------------------- stage A2b: Warau review signal
WARAU_URL = "https://www.warau.jp/contents/point/pointEntrance.php?point_id={}"
FIX = ROOT / "tests" / "fixtures" / "offer_pages"


def _wcand(game, order, pid, title_prefix=""):
    row = {"source": "warau", "url": WARAU_URL.format(pid), "titleHint": f"{title_prefix}{game}（StepUp） 初回アプリインストール後、【StepUpミッション】をクリア 最大 1,000 pt 通帳記載",
           "classification": "likely_game", "isNewToday": True}
    return {"game": game, "key": cand.norm_key(game), "order": order, "rows": [row], "sources": ["warau"], "kindHints": [cand.kind_hint(row["titleHint"])],
            "osHints": [], "likelyGame": True, "listingRewardHintYen": 1000, "newToday": True}


def _fetch(pages):
    log = []

    def f(url):
        log.append(url)
        return pages.get(url, (404, b""))
    return f, log


def test_warau_scan_counts_recent_reviews_and_distinct_reviewers_without_copying_text(tmp_path):
    root = _root(tmp_path, [_wcand("Aaa Game", 1, 1001)])
    f, log = _fetch({WARAU_URL.format(1001): (200, (FIX / "warau_stepup_undated_increase.html").read_bytes())})
    out = tri.warau_review_scan(DATE, root, 10, f, delay=0)
    r = out["results"][0]
    assert r["state"] == "readable" and r["firstPageReviews"] == 30 and r["recentReviews"] >= 1
    assert r["distinctRecentReviewers"] <= r["recentReviews"] and len(log) == 1 and out["requests"] == 1
    assert "title" not in r and "reviewIndex" not in r          # counts only


def test_warau_scan_skips_skyflag_pages_even_when_they_rank_first(tmp_path, monkeypatch):
    root = _root(tmp_path, [_wcand("Flag Game", 0, 3000, "【SKYFLAG】"), _wcand("Aaa Game", 1, 2000)])
    real = tri.triage_offline

    def boosted(c):                       # force the SKYFLAG game to the top of the stage-A queue
        out = real(c)
        if c["game"] == "Flag Game":
            out["score"] = 99.0
        return out
    monkeypatch.setattr(tri, "triage_offline", boosted)
    f, log = _fetch({})
    out = tri.warau_review_scan(DATE, root, 10, f, delay=0)
    assert log == [WARAU_URL.format(2000)] and [r["game"] for r in out["results"]] == ["Aaa Game"]
    # control: without the SKYFLAG filter the boosted game would be requested first
    assert next(i for i in sorted((boosted(c) for c in [_wcand("Flag Game", 0, 3000, "【SKYFLAG】"), _wcand("Aaa Game", 1, 2000)]), key=lambda i: -i["score"]))["game"] == "Flag Game"


def test_warau_scan_never_exceeds_its_get_cap(tmp_path, monkeypatch):
    cands = [_wcand(f"Game {i:03d}", i, 5000 + i) for i in range(tri.MAX_WARAU_SCAN + 15)]
    root = _root(tmp_path, cands)
    f, log = _fetch({})
    out = tri.warau_review_scan(DATE, root, 10_000, f, delay=0)
    assert len(log) == tri.MAX_WARAU_SCAN == out["requests"]
    f2, log2 = _fetch({})
    assert tri.warau_review_scan(DATE, root, 7, f2, delay=0)["requests"] == 7 and len(log2) == 7


def test_warau_scan_records_unreadable_pages_by_state_never_as_zero_reviews(tmp_path):
    root = _root(tmp_path, [_wcand("Aaa Game", 1, 1001), _wcand("Bbb Game", 2, 1002)])
    f, _ = _fetch({WARAU_URL.format(1001): (503, b""), WARAU_URL.format(1002): (200, (FIX / "warau_not_viewable.html").read_bytes())})
    res = tri.warau_review_scan(DATE, root, 10, f, delay=0)["results"]
    assert [r["state"] for r in res] == ["http_error", "not_viewable"] and all("recentReviews" not in r for r in res)


def _write_warau(root, results, date=DATE):
    (root / "research" / "daily-guides" / DATE / tri.WARAU_REVIEWS_FILE).write_text(json.dumps({"productionDate": date, "results": results}), encoding="utf-8")


def _wres(game, recent, distinct, progress):
    return {"game": game, "state": "readable", "firstPageReviews": 30, "recentReviews": recent, "distinctRecentReviewers": distinct, "progressMentions": progress}


def test_warau_reviews_raise_the_probe_order_but_zero_reviews_are_not_penalised(tmp_path):
    cands = [_cand("Aaa Game", 1, 1), _cand("Bbb Game", 2, 2), _cand("Ccc Game", 3, 3)]
    root = _root(tmp_path, cands)
    _write_warau(root, [_wres("Ccc Game", 6, 5, 2), _wres("Aaa Game", 0, 0, 0)])
    out = tri.build(DATE, root)
    by = {i["game"]: i for i in out["items"]}
    assert _order(out)[0] == "Ccc Game" and by["Ccc Game"]["scoreParts"]["warauReviews"] == 3
    assert by["Aaa Game"]["scoreParts"]["warauReviews"] == 0 and "warauReviews" not in by["Bbb Game"]["scoreParts"]
    assert by["Ccc Game"]["verdict"] == "offer_not_probed" and out["warauScan"]["games"] == 2


def test_warau_signal_is_ignored_when_stale_or_malformed(tmp_path):
    root = _root(tmp_path, [_cand("Aaa Game", 1, 1)])
    _write_warau(root, [_wres("Aaa Game", 6, 5, 2)], date="2026-12-01")
    assert tri.build(DATE, root)["warauScan"]["games"] == 0
    _write_warau(root, [{"game": "Aaa Game", "state": "readable", "recentReviews": "6", "distinctRecentReviewers": 5, "progressMentions": 2}])
    assert tri.build(DATE, root)["warauScan"]["games"] == 0
    _write_warau(root, [{**_wres("Aaa Game", 6, 5, 2), "state": "not_viewable"}])
    assert tri.build(DATE, root)["warauScan"]["games"] == 0


def test_progress_mentions_count_only_recent_reviews_with_a_figure():
    revs = [{"name": "a", "attribute": "男性・30代", "date": "2026-12-01", "title": "レベル14までなら2日"},
            {"name": "b", "attribute": "女性・20代", "date": "2026-11-20", "title": "とにかく時間かかる"},
            {"name": "c", "attribute": "女性・40代", "date": "2024-01-01", "title": "3日で終わった"},
            {"name": "a", "attribute": "男性・30代", "date": "2026-11-01", "title": "ステージ10到達"}]
    s = tri.summarise_warau_reviews(revs, DATE)
    assert s == {"firstPageReviews": 4, "recentReviews": 3, "distinctRecentReviewers": 2, "progressMentions": 2}


def _multi(game, order, pids):
    c = _wcand(game, order, pids[0])
    c["rows"] = [dict(c["rows"][0], url=WARAU_URL.format(p)) for p in pids]
    return c


def test_warau_scan_tries_the_newest_offer_first_and_a_second_page_only_when_the_first_shows_no_reviews(tmp_path):
    root = _root(tmp_path, [_multi("Aaa Game", 1, [100, 300, 200])])
    good = (200, (FIX / "warau_stepup_undated_increase.html").read_bytes())
    f, log = _fetch({WARAU_URL.format(300): (200, (FIX / "warau_not_viewable.html").read_bytes()), WARAU_URL.format(200): good})
    out = tri.warau_review_scan(DATE, root, 10, f, delay=0)
    assert [u[-3:] for u in log] == ["300", "200"] and out["requests"] == 2          # newest first, at most 2 pages per game
    assert out["results"][0]["state"] == "readable" and out["results"][0]["url"].endswith("200")
    f2, log2 = _fetch({WARAU_URL.format(300): good})
    tri.warau_review_scan(DATE, root, 10, f2, delay=0)
    assert len(log2) == 1                                                            # a page with reviews stops the search


def test_a_non_stepup_page_that_still_lists_reviews_is_counted(tmp_path, monkeypatch):
    revs = [{"name": "a", "attribute": "男性・30代", "date": "2026-12-01", "title": "レベル14まで2日"}, {"name": "b", "attribute": "女性・20代", "date": "2026-11-20", "title": "楽"}]
    monkeypatch.setattr(tri.sources, "record", lambda url, fetcher=None: {"state": "parse_failed", "offerKey": "warau:1", "httpStatus": 200, "reviewIndex": revs})
    out = tri.warau_review_scan(DATE, _root(tmp_path, [_wcand("Aaa Game", 1, 1001)]), 5, None, delay=0)
    r = out["results"][0]
    assert r["state"] == "parse_failed" and r["distinctRecentReviewers"] == 2 and r["progressMentions"] == 1
    _write_warau(tmp_path, out["results"])
    assert tri.build(DATE, tmp_path)["warauScan"]["games"] == 1


def test_a_readable_page_with_no_parsed_reviews_is_unknown_not_zero_and_the_next_page_is_tried(tmp_path):
    root = _root(tmp_path, [_multi("Aaa Game", 1, [100, 300])])
    f, log = _fetch({WARAU_URL.format(300): (200, (FIX / "warau_single_tile_match.html").read_bytes()),     # readable, no review list
                     WARAU_URL.format(100): (200, (FIX / "warau_stepup_undated_increase.html").read_bytes())})
    out = tri.warau_review_scan(DATE, root, 10, f, delay=0)
    assert len(log) == 2 and out["results"][0]["url"].endswith("100") and "recentReviews" in out["results"][0]


def test_a_single_page_without_a_review_list_records_a_note_and_no_counts(tmp_path):
    root = _root(tmp_path, [_wcand("Aaa Game", 1, 1001)])
    f, _ = _fetch({WARAU_URL.format(1001): (200, (FIX / "warau_single_tile_match.html").read_bytes())})
    row = tri.warau_review_scan(DATE, root, 10, f, delay=0)["results"][0]
    assert row["state"] == "readable" and row["reviewsNote"] == "no_reviews_parsed" and "recentReviews" not in row
    _write_warau(root, [row])
    assert tri.build(DATE, root)["warauScan"]["games"] == 0


def test_a_malformed_warau_results_value_is_ignored_not_a_crash(tmp_path):
    root = _root(tmp_path, [_cand("Aaa Game", 1, 1)])
    for bad in (None, 5, "x", {"a": 1}):
        (root / "research" / "daily-guides" / DATE / tri.WARAU_REVIEWS_FILE).write_text(json.dumps({"productionDate": DATE, "results": bad}), encoding="utf-8")
        assert tri.build(DATE, root)["warauScan"]["games"] == 0
    _write_warau(root, [_wres("Aaa Game", -1, 2, 0)])
    assert tri.build(DATE, root)["warauScan"]["games"] == 0                      # negative counts are rejected


def test_update_log_refuses_to_overwrite_an_unreadable_or_misshapen_log(tmp_path):
    root = _root(tmp_path, [_cand("Aaa Game", 1, 1)], [_res("Aaa Game", 2, 2)])
    path = root / tri.RECORD_LOG
    for bad in ("{not json", json.dumps({"games": []}), json.dumps([1])):
        path.write_text(bad, encoding="utf-8")
        with pytest.raises(tri.RecordLogError):
            tri.update_record_log(DATE, root)
        assert path.read_text(encoding="utf-8") == bad                           # untouched
    path.unlink()
    assert tri.update_record_log(DATE, root)["merged"] == 1                     # a missing log is simply created


def test_cli_writes_the_warau_file_atomically_and_exits_zero(tmp_path, monkeypatch, capsys):
    root = _root(tmp_path, [_wcand("Aaa Game", 1, 1001)])
    monkeypatch.setattr(tri, "ROOT", root)
    monkeypatch.setattr(tri.sources, "_default_fetch", lambda url: (200, (FIX / "warau_stepup_undated_increase.html").read_bytes()))
    assert tri.main(["--date", DATE, "--warau-scan", "5", "--delay", "0"]) == 0
    out = root / "research" / "daily-guides" / DATE / tri.WARAU_REVIEWS_FILE
    assert out.is_file() and not out.with_suffix(".json.tmp").exists() and json.loads(out.read_text(encoding="utf-8"))["requests"] == 1
