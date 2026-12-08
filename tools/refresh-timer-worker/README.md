# 日次更新タイマー（Cloudflare Worker）

GitHub の `schedule:` が毎日 6〜14 時間遅れるため、毎日 01:17 JST に既存の
`Refresh comparison offers (API-free)` を `workflow_dispatch` で起動するだけの小さな Worker です。
ポイントサイトの取得やデータの書き込みは一切しません（取得は従来どおり GitHub Actions が行います）。

## 動作
- Cron: `17 16 * * *`（01:17 JST）と、再試行の `47 16 * * *`（01:47 JST）
- 今日（JST）すでに更新 run が作られていれば何もしない（GitHub の遅延 run との二重実行を防止）
- run 一覧を読めない場合は起動しない（fail closed）
- HTTP からは起動できない（`fetch` は常に 404）
- 既存の GitHub 側の `schedule:` と予備起動はそのまま残す（この Worker が止まっても従来どおり動く）

## 運営者が行う設定（初回のみ）
1. GitHub で **Fine-grained personal access token** を作成
   - Repository access: `POIGAME-LAB/poigamelab` のみ
   - Permissions: **Actions: Read and write**（他は付けない）
   - 有効期限は 1 年程度（期限前に更新）
2. Cloudflare にこの Worker をデプロイし、シークレット `GH_DISPATCH_TOKEN` に 1. のトークンを登録
   - `wrangler deploy` ＋ `wrangler secret put GH_DISPATCH_TOKEN`
3. 翌朝 01:17 JST 以降、Actions の `Refresh comparison offers (API-free)` が `workflow_dispatch` で
   開始されていることを確認

## テスト
`node tests/test_refresh_timer_worker.mjs`
