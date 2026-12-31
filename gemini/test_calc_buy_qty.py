"""
test_calc_buy_qty.py  底上げ方式の受入テスト（pytest不要）
    python gemini/test_calc_buy_qty.py
"""

import paths  # noqa: F401  （ルートへの移動と sys.path の準備）
import json
import math
import threading
import subprocess
import sys
import tempfile
from pathlib import Path

import buy_config as C
from calc_buy_qty import Item, allocate_high_div, ceiling, special_qty

BUDGET = 100_000
ROWS = [  # code, price, held, rating, conditional
    ("1911", 1092, 18, "C", True), ("2479", 213, 51, "C", True), ("3925", 1265, 8, "A", False),
    ("6200", 621, 16, "A", False), ("6294", 1863, 6, "A", False), ("7508", 1393, 13, "A", False),
    ("9360", 2478, 0, "A", False),
]


def items():
    return [Item(c, p, h, r, cond) for c, p, h, r, cond in ROWS]


def test1_expected_quantities():
    q, spent, _ = allocate_high_div(items(), BUDGET)
    assert q == {"1911": 1, "2479": 47, "3925": 14, "6200": 28, "6294": 9, "7508": 7, "9360": 11}, q
    assert round(spent) == 99_977, spent


def test2_never_exceeds_budget():
    for b in (0, 500, 5_000, 50_000, 100_000, 300_000):
        _, spent, _ = allocate_high_div(items(), b)
        assert spent <= b + 1e-9, (b, spent)


def test3_never_exceeds_ceiling():
    its = items()
    q, _, _ = allocate_high_div(its, 1_000_000)
    for it in its:
        assert it.value + q[it.code] * it.price <= ceiling(it) + 1e-9, it.code


def test4_over_ceiling_gets_zero():
    over = Item("AAAA", 1000, 300, "A", False)       # 評価額30万円 > A上限21万円
    over_c = Item("BBBB", 1000, 30, "C", False)      # 3万円 > C上限2.1万円
    q, _, reasons = allocate_high_div([over, over_c, Item("CCCC", 1000, 0, "A", False)], 100_000)
    assert q["AAAA"] == 0 and q["BBBB"] == 0
    assert "上限超過" in reasons["AAAA"] and "上限超過" in reasons["BBBB"]
    assert q["CCCC"] > 0


def test5_leftover_budget_not_forced():
    its = [Item("1111", 1000, 20, "C", False), Item("2222", 1000, 20, "C", False)]   # すでにC上限付近
    q, spent, _ = allocate_high_div(its, 100_000)
    assert q == {"1111": 1, "2222": 1} and spent == 2_000, (q, spent)     # 21,000円まで。残りは使わない


def test6_special_frame():
    assert special_qty(Item("x", 1000, 0, "A", False, special=True)) == 11
    assert special_qty(Item("y", 213, 51, "A", False, special=True)) == 47


def test_conditional_forced_to_C_in_python():
    # Geminiの評価がAでも、条件付き通過はC扱い。さらに追加額は 11,000円まで
    it = Item("1911", 1092, 18, "A", True)
    assert ceiling(it) == min(21_000, it.value + 11_000)
    q, _, _ = allocate_high_div([it], 100_000)
    assert q["1911"] * 1092 <= 11_000 and it.value + q["1911"] * 1092 <= 21_000


def test_tie_break_by_code_string():
    a, b = Item("417A", 1000, 0, "A", False), Item("2000", 1000, 0, "A", False)
    q, _, _ = allocate_high_div([a, b], 1_000)       # 1株分だけ → 文字列順で小さい方
    assert q == {"417A": 0, "2000": 1}


def _run_with_timeout(fn, seconds=2.0):
    """fn を別スレッドで実行し、時間内に終わらなければ「無限ループ」とみなす（SIGALRM は Windows に無いので使わない）。"""
    box = {}

    def target():
        try:
            box["result"] = fn()
        except BaseException as e:  # noqa
            box["error"] = e

    t = threading.Thread(target=target, daemon=True)
    t.start()
    t.join(seconds)
    if t.is_alive():
        raise TimeoutError("無限ループ（時間内に終わらなかった）")
    if "error" in box:
        raise box["error"]
    return box.get("result")


def test_bad_price_does_not_hang():
    for p in (0.0, -5.0, float("nan"), float("inf")):
        q, spent, reasons = _run_with_timeout(
            lambda: allocate_high_div([Item("z", p, 1, "A", False), Item("w", 500, 0, "A", False)], 10_000))
        assert q["z"] == 0 and reasons["z"] == "株価不明" and q["w"] > 0
        assert _run_with_timeout(lambda: special_qty(Item("s", p, 0, "A", False, special=True))) == 0


def test_end_to_end_markdown():
    items_json = []
    for c, p, h, r, cond in ROWS:
        items_json.append({"code": c, "symbol": f"{c}.T", "company": f"銘柄{c}", "price": p, "signal": "〇",
                           "frame": "高配当枠", "rating": r, "reasons": [], "cut_pass": cond,
                           "undecided_pass": False, "judgment": {}})
    items_json.append({"code": "9999", "symbol": "9999.T", "company": "特別銘柄", "price": 1000, "signal": "〇",
                       "frame": "特別枠", "rating": "B", "reasons": [], "cut_pass": False,
                       "undecided_pass": False, "judgment": {}})
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / "j.json").write_text(json.dumps({"model": "t", "generated": "x", "items": items_json}), encoding="utf-8")
        hold = "銘柄コード,購入株数\n" + "\n".join(f"{c},{h}" for c, _, h, _, _ in ROWS) + "\n合計,0\n"
        (d / "p.csv").write_text(hold, encoding="utf-8")
        out = subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "calc_buy_qty.py"), str(d / "j.json"), str(d / "p.csv"),
                              "--mode", "balance", "--date", "2026/12/29"], capture_output=True, text=True)
        assert out.returncode == 0, out.stderr
        md = next(d.glob("purchase_plan_*.md")).read_text(encoding="utf-8")
        assert "予算：100,000円／使用額：99,977円／残額：23円" in md, md
        assert "保有0株です" in md          # 9360 は保有0株
        assert "| 9999 |" in md and "| 11 |" in md
        # fixed モードも動く
        out = subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "calc_buy_qty.py"), str(d / "j.json"), str(d / "p.csv"),
                              "--mode", "fixed", "--date", "2026/12/29"], capture_output=True, text=True)
        assert out.returncode == 0, out.stderr
        assert "予算：" not in next(d.glob("purchase_plan_*.md")).read_text(encoding="utf-8")


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test"):
            try:
                fn()
                print(f"OK   {name}")
            except Exception as e:  # noqa
                fails += 1
                print(f"NG   {name}: {type(e).__name__}: {e}")
    print("すべて成功" if not fails else f"失敗 {fails} 件")
    sys.exit(1 if fails else 0)