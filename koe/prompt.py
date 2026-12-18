"""自分の AI に貼る、台本づくりの指示文。"""
from .styles import STYLES


def build_prompt(topic: str = "", count: int = 10, style: str = "") -> str:
    count = max(1, min(int(count), 200))
    styles = "、".join(STYLES)
    fixed = f"- style はすべて「{style}」にする。\n" if style in STYLES else ""
    return f"""あなたは読み上げ音声の台本を書く人です。次の条件で台本を作ってください。

テーマ: {topic.strip() or "(ここにテーマを書いてください)"}
本数: {count}

条件:
- 1本は1〜2文、長くても80字。声に出して自然な話し言葉。
- 英字・数字・記号は、読み方をひらがなかカタカナで書く。
- style は次の中から選ぶ: {styles}
{fixed}- 返事は下の JSON だけ。前置きや説明は書かない。

{{"items": [{{"id": "001", "text": "読む文", "style": "ふつう"}}]}}
"""
