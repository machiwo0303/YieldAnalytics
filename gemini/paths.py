"""
paths.py
gemini/ 配下のスクリプト共通の準備。各スクリプトの先頭で `import paths` する。

・リポジトリのルートを sys.path に追加する（ルートの buy_config.py を読めるようにする）
・作業フォルダをリポジトリのルートに移す（local/ や output/ の相対パスを、どこから実行しても同じにする）
・環境変数 GEMINI_API_KEY が無いとき、キーのファイルから読み込む（下記）

キーのファイルの探し方（上から順。最初に見つかったものを使う）:
    1. 環境変数 GEMINI_API_KEY（すでに設定されていれば、ファイルは読まない）
    2. 環境変数 GEMINI_KEY_FILE で指定したファイル（run_monthly.sh の --key-file でも指定できる）
    3. local/secrets/gemini_api_key.txt
    4. local/gemini_api_key.txt
ファイルの中身は、キーだけ、または GEMINI_API_KEY=キー の1行（# で始まる行と空行は無視）。
リポジトリの中にあるファイルは、.gitignore に入っていなければ、キーを使わずに止まる。
"""
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

GEMINI_DIR = Path(__file__).resolve().parent
ROOT = GEMINI_DIR.parent
OUTPUT_DIR = GEMINI_DIR / "output"          # 判定結果・購入プラン（.gitignore 対象）

DEFAULT_KEY_FILES = ["local/secrets/gemini_api_key.txt", "local/gemini_api_key.txt"]
KEY_SOURCE = ""                              # キーをどこから得たか（キー自体は入れない）


def _parse_key(text: str) -> Optional[str]:
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower().startswith("export "):
            line = line[7:].strip()
        if "=" in line:
            name, _, value = line.partition("=")
            if name.strip() not in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
                continue
            line = value
        return line.strip().strip('"').strip("'") or None
    return None


def _is_tracked_or_unignored(path: Path) -> bool:
    """リポジトリの中にあって、.gitignore に入っていない（Gitに載る）ファイルならTrue。git が無ければFalse。"""
    try:
        rel = path.resolve().relative_to(ROOT)
    except ValueError:
        return False                         # リポジトリの外なら問題なし
    try:
        inside = subprocess.run(["git", "rev-parse", "--git-dir"], cwd=ROOT, capture_output=True).returncode == 0
        if not inside:
            return False
        ignored = subprocess.run(["git", "check-ignore", "-q", str(rel)], cwd=ROOT).returncode == 0
        return not ignored
    except OSError:
        return False


def load_api_key() -> str:
    """環境変数に無ければ、キーのファイルから読む。見つからなければ空文字。"""
    global KEY_SOURCE
    if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
        KEY_SOURCE = "環境変数"
        return KEY_SOURCE
    candidates = []
    if os.environ.get("GEMINI_KEY_FILE"):
        candidates.append(Path(os.environ["GEMINI_KEY_FILE"]).expanduser())
    candidates += [ROOT / f for f in DEFAULT_KEY_FILES]
    for p in candidates:
        if not p.is_file():
            continue
        if _is_tracked_or_unignored(p):
            sys.exit(f"{p} は .gitignore に入っていません（キーが公開される恐れがあります）。"
                     "対象を .gitignore に追加するか、ファイルをリポジトリの外に置いてください。")
        key = _parse_key(p.read_text(encoding="utf-8-sig"))
        if key:
            os.environ["GEMINI_API_KEY"] = key
            KEY_SOURCE = f"ファイル {p}"
            return KEY_SOURCE
    return ""


if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))
os.chdir(ROOT)
load_api_key()
