"""
buy_config.py
購入額・上限・判定しきい値の設定（makeprompt.py と judge_buy.py / calc_buy_qty.py で共通）

makeprompt.py の冒頭の設定ブロックは、次の1行に置き換えてください:
    from buy_config import BASE_AMOUNT, MAX_RATIO, SIGNAL_MULTIPLIER, RATING_CAP, SPECIAL_CAP, CAP_ALLOW_RATIO
"""

# ===== 購入額の設定 =====
BASE_AMOUNT = 10000                                   # 基本額（円）
MAX_RATIO = 1.1                                       # 許容上限（基本額の1.1倍まで）
SIGNAL_MULTIPLIER = {"☆": 2.0, "◎": 1.5, "〇": 1.0}   # 買いシグナル別の倍率
RATING_CAP = {"A": 200000, "B": 100000, "C": 20000}   # 評価別：買い足し後の評価額の上限（円）
SPECIAL_CAP = 20000                                   # 特別枠：評価に関わらず、買い足し後の評価額の上限（円）
CAP_ALLOW_RATIO = 1.05                                # 上限の許容幅（上限の1.05倍まで）

# ===== 購入量の決め方 =====
# "balance": 底上げ方式（高配当枠は月予算の範囲で、買い足し後の評価額が低い銘柄から1株ずつ配る。シグナル倍率は使わない）
# "fixed"  : 従来方式（銘柄ごとに 基本額 × シグナル倍率）
PURCHASE_MODE = "balance"
BUDGET_HIGH_DIV = 100000                              # 底上げ方式：高配当枠の月予算（円）。特別枠は予算の外

# ===== 利回りの判定しきい値（前期の普通配当 ÷ 現在株価）=====
YIELD_LOW = 0.03            # これ以下は、大きな成長が見込めない場合のみ除外（③）
YIELD_SPECIAL_MAX = 0.025   # これ以下は原則除外。株価2倍の根拠が強い場合のみ特別枠（④）
