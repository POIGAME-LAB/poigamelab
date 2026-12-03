# 日次新規攻略 2026-12-03 REPORT

1. **実行日・データ**：2026-12-03（JST）。candidates／triageの入力 checkedAt＝2026-12-02T22:42:12+00:00（当日）。
2. **調査したゲーム数**：offer_verified 23ゲームのうち、プレイヤー記録を調べたのは22（ワラウ口コミ本文を読んだ6ゲーム＋Web検索16ゲーム）。残り1件（Wood Block Jam 1000レベル到達）は同一ゲームの別案件として除外。
3. **完成記事数**：5本（上限）。
4. **記事**：
   - ハローキティ：マイドリームストア（ワラウiOS207560／Android207563・1,870pt）
   - Wood Block Jam（ワラウAndroid198443・880pt）
   - パズル＆コンクエスト（ワラウiOS209213・24,460pt）
   - 咲庭 ~ひとりの花商い~（ワラウiOS207683・5,310pt）
   - Sand Loop（ワラウiOS208005・8,350pt）
5. **出典の確認**：案件5ページ（計6案件ID）は当日 scripts/daily_guide_evidence.py で取得。出典URL16件すべて当日HTTP 200。ストアはiTunes lookup／ストアページで開発元・IDを確認。
6. **保留・除外**：Gear Fight!ほか16ゲームを保留（実プレイヤーの到達記録が見つからない。検索は1〜2回で、見つからないことの証明ではない）。理由は selection.json。
7. **Draft PR**：作成後にPR本文へ記載。
8. **テスト**：build_daily_guides.py --check 5件ok／check_daily_selection ok／sync_guide_games --check ok／sync_static_guide_links --check ok。指定の日次pytest 352件通過、REPORT.md未作成による1件を除く（本ファイルで解消）。Playwright（PC1280・iPhone13・360px）で横スクロール0・目次リンク解決を5ページ確認。全体pytest（mainとの差分比較）は実行していない。
9. **未確認**：実機プレイ・ポイント付与・ログイン後表示、iPhone Safari実機。口コミ本文はリポジトリに保存していないため、再確認はワラウ案件ページで行う。パズル＆コンクエストのストア表示名は「Puzzles & Conquest」（開発元表記はBUILDING-BLOCKS、説明文と広告主は37GAMES）。咲庭の案件ページはiOSのみで、App Store JPのlookupで同定。初回課金等の購入金額は案件ページに記載なし。
10. **次回への注意**：口コミの多くは旧条件（期限・最終レベルが違う）の投稿で、本文に明記した。公開前に `daily_guide_evidence.py --recheck` で案件を取り直すこと。ブランチは環境指定の claude/magical-ptolemy-ztjd5b を使用（手順書の daily-guides-YYYYMMDD ではない）。
