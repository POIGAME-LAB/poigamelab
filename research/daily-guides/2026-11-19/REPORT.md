# 日次新規攻略 REPORT 2026-11-19

1. **実行日（JST）／取得データ**：2026-11-19。data/new_game_content_queue.json・data/new_game_monitor.json とも checkedAt 2026-11-18T22:57:45Z（JST 11-19 07:57、当日・status=ok）。候補178件。
2. **調査したゲーム数**：15（ワラウ案件ページを直接取得したもの14件＋モッピー合計のみで見送り分は集計外）。
3. **完成記事数**：1本。
4. **記事**：「大家さんになろう！ポイ活攻略｜繁栄レベル15の到達日数と10日の進め方」／ゲーム名：大家さんになろう！（Shimmer Games Co., Ltd.、App Store ID 1645844395、iOSのみ）。ワラウ209342：全6Step・合計960pt・10日以内・増額なし。
5. **出典の確認状況**：M1〜M4（ワラウ案件・App Store・ワラウ口コミ・ポイント換算）は2026-11-19に直接取得しHTTP 200。案件のStep・合計はevidenceと一致（ゲート ok）。実例は独立3名（2026-11-06〜11-17）。
6. **保留・除外**：selection.json 参照。ワラウSKYFLAG系（Purrdoku、Onet Master、Tile Triple Match、Figure Rush、ペアリウム、Crazy Screw、Golden Solitaire、ウッドブロックスマート、Match Fighters）は公開ページ表示不可で保留。モッピーのみの案件は合計のみで保留。ハイローラー ベガスは公開済みで重複。
7. **Draft PR**：作成後に追記（最終メッセージ参照）。
8. **テスト・CI**：最終メッセージ参照。
9. **未確認事項**：実機プレイ・ポイント付与・ログイン後表示・初回課金の購入額・Android案件・iPhone Safari実機。口コミ投稿時のStep構成（レベル6など）が今回（レベル3）と異なる。他ブランチの未マージ攻略は浅いcloneのため未走査（open PRの変更ファイルで確認）。
10. **次回への注意点**：ワラウSKYFLAG案件は大半が表示不可。コインカム案件（Onet Master StepUp等）は今回未取得で、evidenceスクリプトはワラウ専用。Notion現在地の更新が必要。

## 追記：公開前の再確認と案件の差し替え（2026-12-08 JST）

- mainを取り込み（guides.html・sitemap.xml・site-researched-guides.js・build_public_site.py は両方の攻略を残して解消）。
- ワラウ209342を再取得したところ、案件ページが表示されなくなっていた（掲載終了の案内も出ないため、取得ツールは終了理由を判定できない）。記事の現行案件から外し、metadata.limitations に記録。
- 同じゲームの現行案件として COINCOME 10936（iOS）を `--recheck --url` で取得：全5Step・合計970円（通常580円から増額、終了日の記載なし）、インストール日から10日以内。運営者の判断で、この案件に記事を書き直した（条件表・報酬額・反映と成果調査の注意・FAQ・出典M1）。ワラウポイント換算（旧M4）は削除。
- 実例の口コミは11/19にワラウ209342のページで確認したもので、記事にその旨を明記。
- tests/test_daily_guides.py：COINCOMEは掲載中でもHTTP 404で本文が届く（3章の既知仕様・ゲートも同じ扱い）ため、COINCOMEで state=readable の場合だけ404を許可。他サイトの判定は変更なし。
- config/guide_catalog.json に登録し sync_guide_games.py で反映。日次テスト369件passed、全体pytestは62件失敗（mainの既存失敗と同数）。
- 未確認：Android案件、COINCOMEでの実際の反映の様子、初回課金の購入額。
