"""JV-Link の代わり（テスト・体験版のデモ・JV-Link 未導入時の動作確認用）。

本物の COM と同じ呼び出し方（JVInit/JVOpen/JVStatus/JVGets/JVSkip/JVClose/JVCancel/JVRTOpen/JVSetUIProperties）で、
自作の合成データ（rrs.demo.synth）だけを返す。JRA-VAN のデータは入っていない。
"""
from __future__ import annotations


class MockJVLink:
    def __init__(self, races=None, extra_files=None):
        if races is None:
            from ..demo.synth import demo_records
            races = demo_records()
        self.races = races              # [(ra_bytes, [se_bytes])]
        self.extra_files = extra_files or []   # 対象外種別のファイル（JVSkip の確認用）
        self.sid = None
        self._files = []
        self._fi = self._ri = 0
        self.calls = []

    # ---- JV-Link 互換 ----
    def JVInit(self, sid):
        self.calls.append(("JVInit", sid))
        if not sid or len(sid) > 64:
            return -101
        self.sid = sid
        return 0

    def JVSetUIProperties(self):
        return 0

    def _select(self, key_pred):
        files = list(self.extra_files)
        for ra, ses in self.races:
            key = ra[11:27].decode("ascii")
            if key_pred(key):
                files.append([ra] + list(ses))
        self._files, self._fi, self._ri = files, 0, 0
        return files

    def JVOpen(self, dataspec, fromtime, option, readcount=0, downloadcount=0, lastfiletimestamp=""):
        self.calls.append(("JVOpen", dataspec, fromtime, option))
        if self.sid is None:
            return (-201, 0, 0, "")
        if dataspec != "RACE":
            return (-111, 0, 0, "")
        lo, _, hi = fromtime.partition("-")
        hi = hi or "99999999999999"
        files = self._select(lambda k: lo[:8] <= k[:8] <= hi[:8])
        if not files:
            return (-1, 0, 0, "")
        return (0, len(files), 0, "20260101000000")

    def JVRTOpen(self, dataspec, key):
        self.calls.append(("JVRTOpen", dataspec, key))
        if self.sid is None:
            return -201
        files = self._select(lambda k: k == key)
        return 0 if files else -1

    def JVStatus(self):
        return 0

    def JVGets(self, buff, size, filename):
        while self._fi < len(self._files):
            f = self._files[self._fi]
            if self._ri < len(f):
                rec = f[self._ri]
                self._ri += 1
                return (len(rec), memoryview(rec), f"MOCK{self._fi:04d}.jvd")
            self._fi += 1
            self._ri = 0
            return (-1, memoryview(b""), "")
        return (0, memoryview(b""), "")

    def JVSkip(self):
        self._fi += 1
        self._ri = 0
        return 0

    def JVCancel(self):
        return 0

    def JVClose(self):
        self._files = []
        return 0
