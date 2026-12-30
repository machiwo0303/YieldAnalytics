"""
paths.py
gemini/ 配下のスクリプト共通の準備。各スクリプトの先頭で `import paths` する。

・リポジトリのルートを sys.path に追加する（ルートの buy_config.py を読めるようにする）
・作業フォルダをリポジトリのルートに移す（local/ や output/ の相対パスを、どこから実行しても同じにする）
"""
import os
import sys
from pathlib import Path

GEMINI_DIR = Path(__file__).resolve().parent
ROOT = GEMINI_DIR.parent
OUTPUT_DIR = GEMINI_DIR / "output"          # 判定結果・購入プラン（.gitignore 対象）

if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))
os.chdir(ROOT)
