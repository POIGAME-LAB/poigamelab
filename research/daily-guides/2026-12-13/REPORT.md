# 日次新規攻略 REPORT 2026-12-13

1. **実行日（JST）／取得データ**：2026-12-13。入力 checkedAt＝2026-12-12T15:34:36+00:00（当日JST）。main 3ce25c4 を最新化して実行。
2. **調査したゲーム数**：事前検索（段階A2）40ゲーム、ワラウ口コミ先読み40GET、`--probe` 27ゲーム（55リクエスト）→ `offer_verified` 24ゲーム。24ゲーム全部の実プレイヤー記録を検索。
3. **完成記事数**：4本（目標最大5本。根拠が足りない候補では水増ししていない）。
4. **記事**：
   - 君の目的はボクを殺すこと3（boku-wo-korosu-3）：ワラウAndroid189771・StepUp全3Step・1,900pt・60日。
   - The Tower（the-tower）：ワラウiOS210116・StepUp全9Step・3,300pt（課金Step含む）・30日。
   - ハチミツコレクション（honey-collection）：ワラウ169673／169672・アメフリ121259（single）。
   - ハト郵便局（hato-post-office）：ワラウ171529／171528・アメフリ121693（single）。
5. **出典の確認**：案件ページはすべて当日直接取得（SHA-256つき証拠）。記録URLは各ライターが本文を確認。取得できなかった記録（X投稿・hapahare等）は採用していない。
6. **保留・除外**：selection.json 参照。主な保留：リヴリーアイランド（Androidのストア同定不可、前日と同じ）、マイナーファイターズ!（独立1名）、勇者「剣投げるしかねーか」（条件一致3件に届かず）、ラズベリーマッシュ（独立2名・1年超）、Farm Craze・Sort n Loop（同一アプリ未確認）ほか、残りは個人記録0件。
7. **Draft PR**：作成後に追記。
8. **テスト**：日次ゲート `build_daily_guides.py --check` 4件ok、`check_daily_selection.py` ok、`sync_guide_games.py --check` ok、`sync_static_guide_links.js --check` ok。pytest結果はPR本文に記載。
9. **未確認事項**：ポイント付与・実機・ログイン後の表示。Google Playの一部（アプリ内購入表示）。ワラウ以外のサイト（ハピタス・クラシルリワード等）の案件は未確認。アメフリ・ワラウの増額は終了日の記載なし（本文に明記）。
10. **次回への注意**：`daily_guide_evidence.py` にワラウのpoint_idを直接渡すとsingle案件でSUM-MISMATCH／stateなしになる（`PYTHONPATH=. ... --url <案件URL>` で取得する）。リヴリーアイランドはAndroidのストア同定ができれば記録5名で作れる見込み。
