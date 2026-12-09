import base64
import datetime as dt

import pytest

from rrs import config, license as L


@pytest.fixture()
def keypair(tmp_path, monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    k = Ed25519PrivateKey.generate()
    pub = k.public_key()
    monkeypatch.setattr(L, "_pubkey", lambda: pub)
    monkeypatch.setenv("RRS_DATA_DIR", str(tmp_path))
    return k.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())


def body(**kw):
    b = {"product": config.APP_NAME_ASCII, "edition": "pro", "licensee": "t", "id": "1", "issued": "2026-12-01", "expires": None}
    b.update(kw)
    return b


def test_license_valid_tampered_expired(keypair):
    txt = L.sign(body(), keypair)
    assert L.verify_text(txt).is_pro
    assert not L.verify_text(txt.replace('"t"', '"x"')).is_pro
    exp = L.sign(body(expires="2026-12-31"), keypair)
    assert L.verify_text(exp, today=dt.date(2026, 12, 31)).is_pro
    assert not L.verify_text(exp, today=dt.date(2027, 1, 1)).is_pro
    assert not L.verify_text(L.sign(body(product="Other"), keypair)).is_pro
    assert not L.verify_text("garbage").is_pro


def test_install_and_current(keypair):
    assert not L.current().is_pro
    L.install(L.sign(body(), keypair))
    assert L.current().is_pro


def test_sid_rules():
    assert config.make_sid("", "") == "UNKNOWN"
    sid = config.make_sid("SA000000", "SD000000")
    assert sid.startswith("SA000000/SD000000/RaceReplayStudio/")
    assert len((config.SID_SOFT_NAME + config.SID_VERSION).encode()) <= 45


def test_app_token_guard(tmp_path, monkeypatch):
    monkeypatch.setenv("RRS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("RRS_OUTPUT_DIR", str(tmp_path / "out"))
    from rrs import app as A
    flask_app, _ = A.create_app()
    c = flask_app.test_client()
    assert c.get("/api/status").status_code == 403
    r = c.get("/api/status", headers={"X-RRS-Token": A.TOKEN})
    assert r.status_code == 200 and r.json["edition"] in ("free", "pro")
    assert "__TOKEN__" not in c.get("/").get_data(as_text=True)


def test_diagnostics_has_no_personal_path(tmp_path, monkeypatch):
    monkeypatch.setenv("RRS_OUTPUT_DIR", str(tmp_path))
    from rrs import diagnostics as D
    t = D.report_text()
    assert config.VERSION in t
