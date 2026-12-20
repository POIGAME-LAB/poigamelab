# 2026-12-18 日次攻略レポート（Muse集計からの手動制作）

1. 実行日：2026-12-18（JST）。入力：Google Drive「口コミ集計_2026-12-18」（Muse）。案件ページは当日取得。
2. 調査したゲーム数：5（Museの集計の全件）
3. 完成記事：2本
4. 記事：「間違い探し見つけてスポット」（実例15人）、「数学ソリティア」（実例5人）
5. 出典の確認：案件ページ（ワラウ・アメフリ）は当日取得。ワラウの口コミは最後のページまで取得し、採用した人の原文を読んだ。Xの投稿は投稿ページを直接開いて本文・投稿日を確認した。ストア（App Store・Google Play）はこの環境から開けず、開発元・アプリIDは記事に書いていない。
6. 保留・除外：マジンアイランド（直近1年の実例が1人、古い記録は条件の一致を確認できない）、勇者「入部させてください…」（結果の書かれた実例が1人）、グッズソーティング3D（PR #388に記事あり）。
7. Draft PR：作成後に追記
8. テスト：tests/test_daily_guides.py、tests/test_daily_selection_minimum.py、tests/test_sync_guide_games.py
9. 未確認：ワラウ198109の報酬額（読み取れず）、モッピー・COINCOMEの案件、アメフリ数学ソリティアの開発元（同じアプリとは断定していない）
10. 次回への注意：公開前に `--recheck` で金額を取り直す。アメフリは増額表示で終了日の記載なし。

## 追記（2026-12-21 未明 JST・ストアとAndroid案件）
- ササの指示（「3つとも直してから公開」）で直した。
- ストア：日本時間2026-12-21未明にApp Store・Google Playのページを開いて確認し、2本に追記。間違い探し＝App Store id6504279468（Guru Smart Holding Limited）、Google Play find.difference.spot.differences.hidden.puzzle.games.free（Guru Puzzle Game）。説明文は同じだが提供元名が違うため同一会社とは断定していない。数学ソリティア＝App Store id6760752188（UNICO STUDIO／販売元 UNICO STUDIO LLC）、Google Play com.unicostudio.mathsolitaire（Unico Studio）。
- ワラウ198109：2026-12-20にページを読むとAndroid案件で、報酬額は増額の表示（取り消し線つきの旧額→新額、終了日の記載なし）。scripts/guide_offer_sources.py の単一条件の読み取りはこの表示の形に対応していないため、案件証拠は parse_failed のまま。金額は記事・表に入れず、「Android案件で増額表示のため読み取れず」と本文とFAQを直した。金額を表に入れるには読み取り側の修正が要る（別PRで要相談）。
- ワラウ209023（680pt）・202914／202915（1,080pt）、アメフリ135247・137923は、日本時間2026-12-20にページを読んで記事の表と同じことを確認。daily_guide_evidence.py --recheck はこの作業環境からワラウへ直接つながらず未実行。
- sources.json の checkedAt はゲートの都合で記事の作成日（2026-12-18）、実際の確認日時は retrievedAt と retrievalNote に記載。
