# 日次新規攻略 REPORT｜2026-12-12（JST）

1. **実行日と取得データ**：2026-12-12（JST）。mainは 02db8c0。candidates／all_offers_ranking は当日（checkedAt 当日）で stale_input なし。triage（`--probe`）は事前調査40件＋案件ページ確認。
2. **調査したゲーム数**：`offer_verified` 23件（信長の野望 真戦は表記違い2件を同一扱い）を全件、実プレイヤー記録の検索または口コミ確認の対象にした。presearch 40件も全件検索済み。ワラウ口コミ先読み（`--warau-scan 40`）は40リクエスト。
3. **完成記事数**：2本（目標最大5本。基準は緩めていない）。
4. **記事**：
   - Beads Out ポイ活攻略｜レベル500までの実例とStepUp全12Stepの進め方（ワラウAndroid 205592・最大4,000pt・30日）
   - ガーデンスケイプ ポイ活攻略｜90日・全16Stepとレベル200〜700の到達実例（ワラウAndroid 206356・最大4,600pt・90日）
5. **出典の確認状況**：案件ページ2件・Google Play 2件・App Store 1件・換算ページ1件を当日 HTTP 200 で確認。口コミ本文は案件ページの原文で確認（要約ツールの要約は根拠にしていない）。
6. **保留・除外**：selection.json 参照。主な保留理由は、実プレイヤーの記録が見つからない（0件）、日数不明・撤退のみで独立2名・3件に届かない、ストアの同定不足。リヴリーアイランドはワラウ口コミに日数つきの独立4名分の記録があるが、Android版のストアページ（パッケージ）を同定できず保留（次回、同定できれば候補）。信長の野望 真戦（シーズン1…）は別表記の同一ゲームとして除外扱い。
7. **Draft PR**：作成後にPR本文へ記載。
8. **テスト・CI**：`build_daily_guides.py --check` 全件ok、`check_daily_selection.py` ok、`sync_guide_games.py --check` ok、`sync_static_guide_links.js --check` ok、関連pytest（日次ゲート・静的リンク・登録・品質・AdSense・offer系）通過。全体 `pytest` は未実行。Playwright（PC 1280／iPhone 13／360px）の横スクロール・目次・実例パネル・攻略一覧確認は実行（結果はPR本文参照）。GitHub のcheck runs はPR作成後に確認。
9. **未確認事項**：実機プレイ・ポイント付与・ログイン後の表示は未確認。Beads Out は Android 案件のみ（iOS・他ポイントサイトは未確認）。ガーデンスケイプは Android のみ（iOS案件は閲覧不可、App StoreのアプリIDは未確認）。口コミの投稿時期の案件条件は今回と異なる可能性。課金Stepの購入金額は案件ページに記載なし。Notion CONTROL ROOM の事前確認は未実施（更新は最後に試行）。
10. **次回への注意点**：検索で見つかる情報の大半が案件ページと運営側攻略まとめで、独立した個人記録はワラウ口コミに集中する。口コミが20件以上ある `offer_verified` を優先してワラウ案件ページの本文を直接確認すると効率がよい。リヴリーアイランドのAndroidストア同定。検索ログは `record_search_log_sync.py push` で保存する。
