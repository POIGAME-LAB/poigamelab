# museの下書き（2026-12-13）

museが作った攻略記事の下書き2本です。公開ページではありません。`research/` は公開ビルドの対象外で、ビルド・登録・サイトマップへの追加は行っていません。

| ファイル | ゲーム | 案件の確認日 |
| --- | --- | --- |
| blade-war-three-kingdoms-draft.md | ブレードウォー三国 | 2026-12-13 |
| wood-puzzle-screw-draft.md | ウッドパズル：Screw ネジ外すゲーム - 人気 脳トレ | 2026-12-12 |

## 公開前に必要なこと

- 案件条件・報酬・期限の再確認（`daily_guide_evidence.py --recheck` 相当）
- 出典URLがすべて開けること（HTTP 200）と、内容が本文と合っていることの確認
- 本文の「下書きです」「修正履歴」「要追加調査」の整理
- `docs/daily-guide-routine.md` の品質ゲート（`build_daily_guides.py --check`）に合う形式への変換（article.md／metadata.json／sources.json／experiences.json／page.json）
