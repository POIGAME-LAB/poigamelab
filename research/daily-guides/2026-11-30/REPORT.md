# 日次新規攻略 REPORT｜2026-11-30（JST）

毎朝9時の既存Routineとして実行。main aa542ed。`daily_guide_triage.py --probe` による候補調査を使用。

1. **実行日と取得データ**：2026-11-30（JST）。`inputCheckedAt` 2026-11-29T22:42:54Z（JST 11/30、status=ok）。
2. **調査したゲーム数**：候補1,448件・ゲーム1,429件を事前判定。公式ページ確認30件（offer_verified 27・offer_unreadable 3）、リクエスト45/140。実プレイヤー記録を検索したのは23ゲーム（完成2・保留21）。除外3（Bingo Blitz＝open PR #344、ナムコオンラインクレーン・モーリーオンライン＝初回課金条件）、Screw Out 3D は `store_identity_unconfirmed`。
3. **完成記事数**：2本（目標5本。基準を満たした分のみ）。
4. **各記事**
   - ロードモバイル：「ロードモバイル ポイ活攻略｜ヒーロー20人までの進め方と課金Stepの扱い（ワラウ全9Step）」（`lords-mobile-guide.html`）。ワラウAndroid209050、全9Step・9,800pt（課金Step2件 2,050pt）、30日以内。直近1年以内の独立7名（完了5・途中終了2）。iOSのワラウ案件は表示不可、モッピーiOSはStep内訳が非公開のため根拠に使っていない。
   - 引っ越しペンギン：「引っ越しペンギン ポイ活攻略｜31周の進め方と広告の付き合い方（ワラウ全6Step）」（`moving-penguin-guide.html`）。ワラウiOS174282・Android174284、全6Step・420pt（265pt→420ptの増額、終了日の記載なし）、30日以内、課金Stepなし。直近1年以内の独立7名（日数が数字なのは「3日で31回」の1名）。
5. **出典の確認状況**：案件ページは当日直接取得（SHA-256つき）。ストア・攻略記事のURLのHTTP 200は下記「テスト」参照。
6. **保留・除外**：selection.json 参照。ウッドパズル：Screw はワラウ口コミが豊富（日数つき12日・21日・27日など）だが、ワラウの広告主（LifePulse Puzzle Game Studio）とApp Storeの同名アプリの提供元（LONGSEA LINK LIMITED）が一致せず、同定できず保留。そのほかのモッピー単一条件・アメフリのゲームは口コミ0件・個人記録なしで保留。
7. **Draft PR**：作成後にPR本文へ記載。
8. **テスト**：`build_daily_guides.py --check` 全件ok、`check_daily_selection.py` ok、`sync_guide_games.py --check` ok、`sync_static_guide_links.js --check` ok、指定pytest（下記）。
9. **未確認事項**：実機プレイ・ポイント付与・ログイン後表示・iPhone Safari実機。ロードモバイルのiOS案件の金額。引っ越しペンギンの増額終了日、ほかのポイントサイトの案件。Googleストア上の引っ越しペンギンのパッケージ名は、ページが200で提供元EAGLE, K.K.と表示されることまで確認。
10. **次回への注意**：ワラウ口コミのある案件は日数・時間つきの記録が見つかりやすい。ウッドパズル：Screw は、ワラウ案件ページからストアのアプリIDを特定できれば（例：案件ページのストアリンクや広告主名での再確認）記事化できる材料がある。モッピー単一条件の多くは口コミ0件。
