"""JV-Link（JRA-VAN Data Lab. のサーバ通信モジュール）を使ったデータ取得。

参照: JRA-VAN「JV-Linkインターフェース仕様書」Ver.4.9.0.1、SDK Ver.5.0.0 同梱の Python サンプル（64bit）。
- JV-Link は ActiveX COM コントロール（ProgID: "JVDTLab.JVLink"）。Windows 専用。
- SDK 5.0.0 から 64bit 版 JV-Link が提供される。本ソフトは 64bit 版を前提とする（32bit 版とは利用キーが別）。
- 通信は JV-Link が JRA-VAN のサーバとだけ行う。本ソフトが競馬データを外部へ送ることはない。

このモジュールはデータを「読む」だけで、取得したレコードをファイルに保存・書き出しする機能は持たない
（保存は JV-Link 自身のローカル保存のみ。本ソフトは推定と描画に必要な項目を PC 内のキャッシュに持つ）。
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Iterator

from .. import config

# 戻り値 → 利用者向けの説明（仕様書「３．コード表」をもとに、利用者が自分で直せる手順を書く）
ERRORS = {
    -1: ("該当データがありません", "指定した期間に新しいデータがありません。期間を変えて取得してください。"),
    -2: ("セットアップがキャンセルされました", "もう一度「データ取得」を押し、セットアップ画面で取り込みを開始してください。"),
    -100: ("JV-Link の設定を保存できませんでした", "Windows を再起動してからもう一度お試しください。続く場合は JRA-VAN へお問い合わせください。"),
    -101: ("ソフトウェア ID が設定されていません", "本ソフトの不具合です。サポートへ「診断情報」を添えてご連絡ください。"),
    -102: ("ソフトウェア ID が長すぎます", "本ソフトの不具合です。サポートへ「診断情報」を添えてご連絡ください。"),
    -103: ("ソフトウェア ID が不正です", "本ソフトの不具合です。サポートへ「診断情報」を添えてご連絡ください。"),
    -111: ("データ種別の指定が不正です", "本ソフトの不具合です。サポートへ「診断情報」を添えてご連絡ください。"),
    -112: ("取得開始日時の指定が不正です", "期間の指定を確認してください。"),
    -113: ("取得終了日時の指定が不正です", "期間の指定を確認してください。"),
    -114: ("レース指定が不正です", "レースを選び直してください。"),
    -115: ("取得方法の指定が不正です", "本ソフトの不具合です。サポートへご連絡ください。"),
    -116: ("データ種別と取得方法の組み合わせが不正です", "本ソフトの不具合です。サポートへご連絡ください。"),
    -201: ("JV-Link の初期化が行われていません", "本ソフトを再起動してください。"),
    -202: ("前回の取得が終了していません", "本ソフトを再起動してください。"),
    -203: ("取得が開始されていません", "本ソフトを再起動してください。"),
    -211: ("JV-Link の設定（レジストリ）が不正です", "JV-Link を再インストールしてください。続く場合は JRA-VAN へお問い合わせください。"),
    -301: ("利用キーの認証に失敗しました", "利用キーが正しいか確認してください。別の PC で同じ利用キーを使うと発生します（JRA-VAN の手続きが必要です）。"),
    -302: ("Data Lab. の有効期限が切れています", "JRA-VAN Data Lab. の契約状況を確認してください。"),
    -303: ("利用キーが設定されていません", "「JV-Link の設定」から利用キーを登録してください。"),
    -305: ("JRA-VAN の利用規約に同意していません", "JV-Link の利用規約同意画面で同意してください。"),
    -401: ("JV-Link 内部エラー", "JRA-VAN へお問い合わせください。"),
    -411: ("サーバーエラー（404）", "JRA-VAN のお知らせを確認し、しばらくしてからお試しください。"),
    -412: ("サーバーエラー（403）", "JRA-VAN のお知らせを確認し、しばらくしてからお試しください。"),
    -413: ("サーバーエラー", "しばらくしてからお試しください。"),
    -421: ("サーバーの応答が不正です", "しばらくしてからお試しください。"),
    -431: ("サーバー内部エラー", "しばらくしてからお試しください。"),
    -502: ("ダウンロードに失敗しました", "ネットワークやセキュリティソフトの設定を確認し、もう一度お試しください。"),
    -503: ("データファイルが見つかりません", "もう一度データを取得してください。"),
    -504: ("JRA-VAN のサーバーがメンテナンス中です", "メンテナンス終了後にお試しください。"),
}


class JVLinkError(Exception):
    def __init__(self, where: str, code: int):
        self.where, self.code = where, code
        title, hint = ERRORS.get(code, (f"JV-Link エラー（{code}）", "サポートへ「診断情報」を添えてご連絡ください。"))
        super().__init__(f"{title}（{where} {code}）。{hint}")
        self.title, self.hint = title, hint


@dataclass
class OpenResult:
    code: int
    read_count: int
    download_count: int
    last_file_timestamp: str


def create_com():
    """本物の JV-Link（Windows + pywin32 が必要）。"""
    import win32com.client  # noqa: PLC0415  Windows 専用
    return win32com.client.Dispatch("JVDTLab.JVLink")


class JVLinkClient:
    """JV-Link の薄いラッパー。com には本物（create_com）か、テスト用の MockJVLink を渡す。"""

    WANT = ("RA", "SE")

    def __init__(self, com=None, sid: str | None = None):
        self.com = com if com is not None else create_com()
        self.sid = sid or config.SID
        self._inited = False

    def init(self):
        ret = int(self.com.JVInit(self.sid))
        if ret != 0:
            raise JVLinkError("JVInit", ret)
        self._inited = True

    def settings_dialog(self):
        """JV-Link 標準の設定画面（利用キー・保存先など）。"""
        ret = int(self.com.JVSetUIProperties())
        if ret != 0:
            raise JVLinkError("JVSetUIProperties", ret)

    def open(self, dataspec: str, fromtime: str, option: int) -> OpenResult:
        ret = self.com.JVOpen(dataspec, fromtime, option, 0, 0, "")
        # pywin32 では out 引数がタプルで返る（SDK サンプルの「環境差対応」と同じ扱い）
        if isinstance(ret, (list, tuple)):
            r = OpenResult(int(ret[0]), int(ret[1] or 0), int(ret[2] or 0), str(ret[3] or ""))
        else:
            r = OpenResult(int(ret), 0, 0, "")
        if r.code not in (0, -1):
            self.close()
            raise JVLinkError("JVOpen", r.code)
        return r

    def wait_download(self, total: int, progress: Callable[[int, int], None] | None = None,
                      cancel: Callable[[], bool] | None = None, poll: float = 0.5):
        while True:
            st = int(self.com.JVStatus())
            if st < 0:
                self.close()
                raise JVLinkError("JVStatus", st)
            if progress:
                progress(st, total)
            if st >= total:
                return
            if cancel and cancel():
                self.com.JVCancel()
                self.close()
                raise JVLinkError("JVCancel", -2)
            time.sleep(poll)

    def records(self, want=WANT, cancel: Callable[[], bool] | None = None) -> Iterator[bytes]:
        """JVGets で 1 レコードずつ返す。対象外の種別のファイルは JVSkip で読み飛ばす。"""
        size = 110000
        while True:
            if cancel and cancel():
                self.com.JVCancel()
                return
            ret = self.com.JVGets(bytearray(size), size, bytearray())
            code, mem = int(ret[0]), ret[1]
            if code > 0:
                raw = mem.tobytes() if hasattr(mem, "tobytes") else bytes(mem)
                spec = raw[:2].decode("ascii", "replace")
                if spec in want:
                    yield raw[:code]
                else:
                    self.com.JVSkip()  # 1 ファイル = 1 種別（仕様書 JVSkip）
            elif code == -1:
                continue  # ファイルの切り替わり
            elif code == 0:
                return
            elif code == -3:
                time.sleep(0.2)  # ダウンロード中
            else:
                raise JVLinkError("JVGets", code)

    def close(self):
        try:
            self.com.JVClose()
        except Exception:  # noqa: BLE001
            pass

    # ---- 本ソフトで使う取得方法 ----
    def fetch_race_period(self, date_from: str, date_to: str, option: int = 1, **kw) -> Iterator[bytes]:
        """蓄積系「RACE」（RA・SE などを含む）を期間指定で取得する。
        date_*: YYYYMMDD。option 1=通常データ、4=ダイアログ無しセットアップ（初回のみダイアログ）。"""
        if not self._inited:
            self.init()
        r = self.open("RACE", f"{date_from}000000-{date_to}235959", option)
        try:
            if r.code == -1:
                return
            if r.download_count:
                self.wait_download(r.download_count, kw.get("progress"), kw.get("cancel"))
            yield from self.records(cancel=kw.get("cancel"))
        finally:
            self.close()

    def fetch_race_realtime(self, race_key16: str) -> Iterator[bytes]:
        """速報系「0B12」（成績確定後のレース情報）を 1 レース指定で取得する。key = YYYYMMDDJJKKHHRR。"""
        if not self._inited:
            self.init()
        ret = int(self.com.JVRTOpen("0B12", race_key16))
        if ret not in (0, -1):
            self.close()
            raise JVLinkError("JVRTOpen", ret)
        try:
            if ret == -1:
                return
            yield from self.records()
        finally:
            self.close()
