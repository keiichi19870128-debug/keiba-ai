"""【販売者専用・製品に同梱しない】ライセンスファイルの発行。

  鍵の作成（最初に 1 回。秘密鍵はリポジトリの外の安全な場所に保管）:
    python make_license.py init <秘密鍵の保存先>
    → rrs/license_pub.txt（公開鍵）を書き換える。公開前に必ず自分の鍵で作り直すこと。
  発行:
    python make_license.py issue <秘密鍵> <購入者名> [--days 365] [--id ORDER123] > 購入者名.rrslic
"""
import argparse
import base64
import datetime as dt
import secrets
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from rrs import config, license as L  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("init")
    a.add_argument("key_out")
    b = sub.add_parser("issue")
    b.add_argument("key")
    b.add_argument("licensee")
    b.add_argument("--days", type=int, default=0, help="0 は無期限")
    b.add_argument("--id", default="")
    x = ap.parse_args()
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    if x.cmd == "init":
        out = Path(x.key_out)
        if out.exists():
            sys.exit("既に存在します（上書きしません）")
        k = Ed25519PrivateKey.generate()
        raw = k.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
        out.write_text(base64.b64encode(raw).decode())
        pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        (HERE.parent / "rrs" / L.PUBKEY_FILE).write_text(base64.b64encode(pub).decode() + "\n")
        print("秘密鍵:", out, " 公開鍵を rrs/license_pub.txt に書きました")
        return
    raw = base64.b64decode(Path(x.key).read_text().strip())
    body = {"product": config.APP_NAME_ASCII, "edition": "pro", "licensee": x.licensee,
            "id": x.id or secrets.token_hex(6), "issued": dt.date.today().isoformat(),
            "expires": (dt.date.today() + dt.timedelta(days=x.days)).isoformat() if x.days else None}
    print(L.sign(body, raw))


if __name__ == "__main__":
    main()
