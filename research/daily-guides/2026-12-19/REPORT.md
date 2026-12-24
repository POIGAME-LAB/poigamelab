# 日次新規攻略 REPORT 2026-12-19（Routine・4本）

1. **経緯**：Routine（定期実行）が、MuseのGoogleドライブの集計「口コミ集計_2026-12-19」（5ゲーム）から記事にできるゲームを探しました。
2. **完成記事数**：4本（Double Number Merging、Alice's Mergeland、サバイバルアイランド（船LV.6到達）、Idle Food Bar）。
3. **出典の確認**：案件は `daily_guide_evidence.py` で当日取得（2026-12-19）。ワラウは案件192382・208490・208496・200255・180770・180771、アメフリはAlice's Mergelandの141943・140892です。
4. **使った口コミ**：Museの表は使わず、ワラウの口コミ欄を新着順で最後のページまで自分で取得して原文を読みました（192382：13件、208490：11件、200255：5件、180770：32件。船LV.9の176283は参考に21件）。Museの表と、投稿者名・日付・内容が食い違う箇所が複数あったため、原文を優先しました。Xの投稿は、URLを開いて本文を確認できたものだけ使い、投稿日はURLの投稿IDから計算しました（Museの記載と一致）。
5. **採用人数**：Double Number Merging 6人（ワラウ3＋X3）、Alice's Mergeland 7人（ワラウ）、サバイバルアイランド 3人（ワラウ）、Idle Food Bar 4人（ワラウ3＋X1）。
6. **保留**：Happy Chef Mania: Cooking Gameは、ワラウの案件ページが特定できず口コミが読めないため、実例が2人（X）で3件に届かず保留しました。
7. **使わなかったもの**：のんさん（X・2025年4月）はレベル8の旧条件、Alice's Mergelandの2023〜2024年のX投稿は案件の構成が現在と同じと確認できない、サバイバルアイランドの船LV.9の口コミと2024年のX投稿は条件が違う、Idle Food Barの同文面の口コミ（ジン／となりのトロロ）は同一人物の可能性があるため、いずれも人数に数えていません。
8. **未確認**：App Store・Google Playのページはこの環境から開けず、4本とも開発元・アプリIDを記載していません（案件ページの広告主表示のみ記載）。ワラウ以外の案件（アメフリのDouble Number Merging等は金額を読み取れず）、実機プレイ、実際のポイント付与も未確認です。
9. **公開について**：このPRをマージするとサイトに公開されます。公開前に `--recheck` で金額を取り直します。Draftのままにしています。

## 追記（2026-12-22 JST・ササの指示で直し）
- ササの指示（「両方直す」）で、4本にストアの記載を追加。App Store・Google Playのページを日本時間2026-12-22にクラウドブラウザで開いて確認した。
- Double Number Merging：App Store id6736434801（デベロッパ puzzle studio／販売元 PUZZLE STUDIO COMPANY LIMITED）。案件はiOSのみ。
- Alice's Mergeland：Google Play com.hiplay.mergegames.mergeland.free（HiPlay Games）、App Store id1610319409（Xian Fu。デベロッパのサイトはHiPlay）。
- サバイバルアイランド：Google Play com.jlyt.SurvivorIsland（Longames）、App Store id6451130382（MOBIBRAIN TECHNOLOGY PTE. LTD.、著作権 Longames TEC）。
- Idle Food Bar：App Store id6465174507（First Magic Co.,Ltd）。Google Play com.idle.food.bar.tycoon（MAGIC SEVEN CO., LIMITED）は提供元名が広告主と違うため同一と断定していない。
- Alice's Mergelandのアメフリ案件の期限を「クリック日から」→「インストール日から」に修正。案件ページには「獲得条件達成期限はインストール日から起算して30日以内」とある。guide_offer_sources.py の期限の読み取りが、Step名に「30日以内に」があると、ページ内の「広告クリックから1時間以内に起動」の文だけで起算日をクリック日と判断していた（スクリプトの修正は別途）。
- ワラウ・アメフリの金額は日本時間2026-12-22に案件ページを読んで、記事の表と同じことを確認。daily_guide_evidence.py --recheck はこの作業環境からワラウ・アメフリへ直接つながらず未実行。
- sources.json の checkedAt はゲートの都合で記事の作成日（2026-12-19）、実際の確認日時は retrievedAt と retrievalNote に記載。

## 追記（2026-12-24 JST・6日分のPRを1本にまとめるときの直し）
- 運営者の指示（「tiktok liteも入れてほしい／それでまとめて」）で、残っていた下書きPR 6本（12記事）を1本にまとめた。登録ファイル（config・games.csv・一覧・sitemap・公開ビルド許可）は最新のmainから作り直した。mainへの取り込み・公開はしていない。
- 案件は全件を `--recheck` で取り直した（`evidence/*-offers-recheck-20261224.json`）。ワラウの口コミは、当日に全ページを取得したものと照らし合わせた。
- Alice’s Mergeland：アメフリ（141943・140892）の合計が22,630pt→26,520pt（2,652円、通常1,619円）に変わったため、level15・level21の報酬、合計、計算、FAQを直した。「ほかの6人」の内訳も原文に合わせた（level18で撤退1人、level16まで1人、level15までにやめた人4人）。
- Double Number Merging・サバイバルアイランド：引用の書き方を原文に合わせた。Idle Food Bar を含む3本の条件と金額は変化なし。
- Double Number Merging・Alice’s Mergeland・Idle Food Bar：ワラウiOSの「Appにトラッキングしないように要求」をタップすると対象外になる条件が抜けていたため、ポイント反映の注意に追記。
