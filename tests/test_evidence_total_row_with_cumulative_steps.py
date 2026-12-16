"""Regression: a Step whose condition starts with 累計 must not cut the Warau StepUp table (point_id 207966)."""
from scripts import daily_guide_evidence as ev

PAGE = """<html><head><title>テスト（StepUp）｜ワラウ</title></head><body>
獲得条件
達成条件
獲得pt
火炉レベル5達成
15
pt
累計課金金額 3,000円以上達成
500
pt
火炉レベル25達成
2,100
pt
累計
2,615
pt
本日インストールの場合、達成期限は
2027年1月11日
です
■獲得条件
新規アプリインストール後、インストール日から起算して30日以内に条件をクリア
</body></html>"""


def test_cumulative_step_does_not_truncate_table():
    out = ev.parse_offer(PAGE)
    assert [s["rewardPt"] for s in out["steps"]] == [15, 500, 2100]
    assert out["totalPt"] == 2615
    assert out["stepSumMatchesTotal"] is True
