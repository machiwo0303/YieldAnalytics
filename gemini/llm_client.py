"""
llm_client.py
Gemini API 呼び出しの共通部品（購入判定・売却判定で共用）

必要なもの:
    pip install "google-genai>=2.0.0" pydantic
    環境変数 GEMINI_API_KEY にAPIキーを設定する（コードやGitには書かない）

使い方:
    python llm_client.py --list-models   # このAPIキーで使えるモデルを表示
    python llm_client.py --ping          # キーとモデルの疎通確認

他のスクリプトから:
    from llm_client import generate_json
    result = generate_json(prompt, MySchema, use_url_context=True)
    result.parsed      # MySchema のインスタンス
    result.url_status  # URL context の取得結果（デバッグ用）
"""
from __future__ import annotations

import paths  # noqa: F401  （ルートへの移動と sys.path の準備）

import argparse
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Type, TypeVar

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)

# 既定モデル。環境変数 GEMINI_MODEL か、呼び出し時の model= で変えられる
DEFAULT_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")

# 無料枠のRPM（AI Studioの「レート制限」画面の値、2026/12/20時点）。
# モデルを足したらここにも足す。未登録のモデルは DEFAULT_RPM で動く
MODEL_RPM: Dict[str, int] = {
    "gemini-3.5-flash-lite": 15,
    "gemini-3.1-flash-lite": 15,
    "gemini-3.6-flash": 5,
    "gemini-3.8-flash": 5,
    "gemini-3-flash-preview": 5,
}
DEFAULT_RPM = 5


class RateLimiter:
    """RPM上限を超えないよう、呼び出し間隔を空ける"""

    def __init__(self, rpm: int):
        self.interval = 60.0 / max(rpm, 1) + 1.0  # 余裕を1秒足す
        self._last = 0.0

    def wait(self) -> None:
        gap = self._last + self.interval - time.monotonic()
        if gap > 0:
            time.sleep(gap)
        self._last = time.monotonic()


_limiters: Dict[str, RateLimiter] = {}
_client_cache = None


def _get_limiter(model: str) -> RateLimiter:
    if model not in _limiters:
        _limiters[model] = RateLimiter(MODEL_RPM.get(model, DEFAULT_RPM))
    return _limiters[model]


class MissingKeyError(RuntimeError):
    """APIキー未設定。リトライしても直らないので、すぐ止める。"""


def _get_client():
    global _client_cache
    if _client_cache is None:
        if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
            raise MissingKeyError("環境変数 GEMINI_API_KEY が設定されていません（使っているシェルに合った方法で設定してください）")
        from google import genai  # ここで読み込む（未インストール時に分かりやすく失敗させる）

        _client_cache = genai.Client()  # 環境変数のキーを自動で使う
    return _client_cache


@dataclass
class LLMResult:
    parsed: Any
    raw_text: str
    model: str
    elapsed_sec: float
    attempts: int
    usage: Dict[str, Any] = field(default_factory=dict)
    url_status: List[Dict[str, Any]] = field(default_factory=list)


# ---------- レスポンスの読み取り（SDKの型の違いに備えて、dictでも属性でも読める） ----------
def _get(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _dump(obj: Any) -> Dict[str, Any]:
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return obj
    if hasattr(obj, "model_dump"):
        try:
            return obj.model_dump(mode="json")
        except Exception:
            pass
    return {"repr": str(obj)}


def _strip_code_fence(text: str) -> str:
    t = text.strip()
    m = re.match(r"^```(?:json)?\s*(.*?)\s*```$", t, re.DOTALL)
    return m.group(1) if m else t


def _extract_text(interaction: Any) -> str:
    text = _get(interaction, "output_text")
    if text:
        return _strip_code_fence(text)
    for step in reversed(_get(interaction, "steps", []) or []):
        if _get(step, "type") == "model_output":
            for block in _get(step, "content", []) or []:
                if _get(block, "type") == "text" and _get(block, "text"):
                    return _strip_code_fence(_get(block, "text"))
    raise ValueError("モデルの出力テキストが見つかりません")


def _collect_url_status(interaction: Any) -> List[Dict[str, Any]]:
    out = []
    for step in _get(interaction, "steps", []) or []:
        if _get(step, "type") == "url_context_result":
            out.append(_dump(step))
    return out


# ---------- エラーの分類 ----------
def _is_daily_quota(msg: str) -> bool:
    m = msg.lower()
    return "perday" in m or "per day" in m or "daily" in m


def _is_rate_limit(msg: str) -> bool:
    m = msg.lower()
    return "429" in msg or "resource_exhausted" in m or "quota" in m


def _is_fatal(msg: str) -> bool:
    return any(k in msg for k in ("NOT_FOUND", "INVALID_ARGUMENT", "PERMISSION_DENIED", "UNAUTHENTICATED"))


# ---------- 本体 ----------
def generate_json(
    prompt: str,
    schema: Type[T],
    *,
    model: Optional[str] = None,
    use_url_context: bool = False,
    max_retries: int = 3,
) -> LLMResult:
    """プロンプトを送り、schema（pydanticモデル）に沿ったJSONを受け取って検証する。

    use_url_context=True にすると、プロンプト内のURLの内容をモデルが読む（URL context）。
    """
    model = model or DEFAULT_MODEL
    limiter = _get_limiter(model)

    kwargs: Dict[str, Any] = dict(
        model=model,
        input=prompt,
        response_format={
            "type": "text",
            "mime_type": "application/json",
            "schema": schema.model_json_schema(),
        },
    )
    if use_url_context:
        kwargs["tools"] = [{"type": "url_context"}]

    last_err: Optional[Exception] = None
    for attempt in range(1, max_retries + 1):
        limiter.wait()
        t0 = time.time()
        try:
            client = _get_client()
            interaction = client.interactions.create(**kwargs)
            text = _extract_text(interaction)
            parsed = schema.model_validate_json(text)
            return LLMResult(
                parsed=parsed,
                raw_text=text,
                model=model,
                elapsed_sec=round(time.time() - t0, 1),
                attempts=attempt,
                usage=_dump(_get(interaction, "usage")),
                url_status=_collect_url_status(interaction),
            )
        except (ValidationError, ValueError, json.JSONDecodeError) as e:
            # JSONの形が崩れた場合は、少し待って再試行
            last_err = e
            print(f"[llm_client] 出力の検証に失敗（{attempt}/{max_retries}）: {str(e)[:200]}")
            time.sleep(3)
        except MissingKeyError:
            raise
        except Exception as e:  # APIエラー
            msg = str(e)
            if _is_daily_quota(msg):
                raise RuntimeError("1日あたりの上限（RPD）に達しました。日付が変わる（太平洋時間の0時）まで待ってください") from e
            if _is_fatal(msg):
                raise RuntimeError(f"リクエストが拒否されました（モデル名・キー・スキーマを確認）: {msg[:300]}") from e
            last_err = e
            wait = 30 * attempt if _is_rate_limit(msg) else 5 * 2 ** (attempt - 1)
            print(f"[llm_client] APIエラー（{attempt}/{max_retries}）: {msg[:200]} -> {wait}秒待って再試行")
            time.sleep(wait)
    raise RuntimeError(f"{max_retries}回試しましたが失敗しました: {last_err}") from last_err


# ---------- 動作確認用 ----------
class Ping(BaseModel):
    ok: bool
    message: str


def list_models() -> None:
    client = _get_client()
    try:
        for m in client.models.list():
            print(getattr(m, "name", m))
    except Exception as e:
        print(f"モデル一覧を取得できませんでした: {e}")
        print("AI Studioの「レート制限」画面で、使えるモデルを確認してください")


def _main() -> None:
    ap = argparse.ArgumentParser(description="Gemini API 共通クライアントの動作確認")
    ap.add_argument("--list-models", action="store_true", help="使えるモデルを一覧表示")
    ap.add_argument("--ping", action="store_true", help="疎通確認（1回だけAPIを呼ぶ）")
    ap.add_argument("--model", default=None, help=f"モデル名（既定: {DEFAULT_MODEL}）")
    args = ap.parse_args()

    if args.list_models:
        list_models()
    elif args.ping:
        r = generate_json(
            "ok を true、message を「疎通OK」にしたJSONを返してください。",
            Ping,
            model=args.model,
        )
        print(f"model={r.model} / {r.elapsed_sec}秒 / 試行{r.attempts}回 / usage={r.usage}")
        print(r.parsed)
    else:
        ap.print_help()


if __name__ == "__main__":
    _main()
