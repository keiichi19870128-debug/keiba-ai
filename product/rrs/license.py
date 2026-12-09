"""ライセンス（無料版 / 有料版）。サーバー不要のオフライン署名方式（Ed25519）。

- ライセンスファイル（.rrslic）= JSON 本体 + 署名。販売者だけが持つ秘密鍵で署名し、製品には公開鍵だけを入れる。
- 利用者の PC からライセンス確認のための通信はしない（競馬データも個人情報も送らない）。
- 無料版: 1280×720（Shorts は 720×1280）・MP4 と透過 WebM・「無料版」の透かし。登録基準14の「機能制限版」に当たる。
"""
from __future__ import annotations

import base64
import datetime as dt
import json
from dataclasses import dataclass
from pathlib import Path

from . import config

PUBKEY_FILE = "license_pub.txt"   # 製品に同梱する公開鍵（base64）


@dataclass
class License:
    edition: str = "free"
    licensee: str = ""
    license_id: str = ""
    expires: str | None = None   # YYYY-MM-DD（None は無期限）
    message: str = "無料版"

    @property
    def is_pro(self) -> bool:
        return self.edition == "pro"


def _pubkey():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    p = Path(__file__).resolve().parent / PUBKEY_FILE
    raw = base64.b64decode(p.read_text().split()[0])
    return Ed25519PublicKey.from_public_bytes(raw)


def canonical(body: dict) -> bytes:
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def verify_text(text: str, today: dt.date | None = None) -> License:
    from cryptography.exceptions import InvalidSignature
    try:
        doc = json.loads(text)
        body, sig = doc["body"], base64.b64decode(doc["sig"])
    except (ValueError, KeyError, TypeError):
        return License(message="ライセンスファイルの形式が正しくありません")
    try:
        _pubkey().verify(sig, canonical(body))
    except InvalidSignature:
        return License(message="ライセンスの署名が一致しません（ファイルが壊れているか、別の製品のものです）")
    if body.get("product") != config.APP_NAME_ASCII:
        return License(message="別の製品のライセンスです")
    exp = body.get("expires")
    today = today or dt.date.today()
    if exp and today > dt.date.fromisoformat(exp):
        return License(message=f"ライセンスの期限（{exp}）が過ぎています。無料版として動作します")
    return License(edition=body.get("edition", "free"), licensee=body.get("licensee", ""), license_id=body.get("id", ""),
                   expires=exp, message="有料版" if body.get("edition") == "pro" else "無料版")


def license_path() -> Path:
    return config.data_dir() / "license.rrslic"


def current() -> License:
    p = license_path()
    if not p.exists():
        return License()
    return verify_text(p.read_text(encoding="utf-8"))


def install(text: str) -> License:
    lic = verify_text(text)
    if lic.is_pro:
        license_path().write_text(text, encoding="utf-8")
    return lic


def sign(body: dict, private_key_bytes: bytes) -> str:
    """販売者用（devtools/make_license.py から使う）。"""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    k = Ed25519PrivateKey.from_private_bytes(private_key_bytes)
    return json.dumps({"body": body, "sig": base64.b64encode(k.sign(canonical(body))).decode()}, ensure_ascii=False, indent=1)
