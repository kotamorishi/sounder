"""別の Python 環境で動く補助（airplay_send.py・qwen_server.py）のテスト。

pyatv や mlx は入っていないので、空の代役を入れて読み込み、自前の部分だけを確かめる。
"""

import asyncio
import contextlib
import importlib.util
import io
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def load(path, stubs):
    mods = {}
    for name, attrs in stubs.items():
        m = mods[name] = types.ModuleType(name)
        m.__path__ = []
        for k, v in attrs.items():
            setattr(m, k, v)
    for name, m in mods.items():
        parent, _, leaf = name.rpartition(".")
        if parent in mods:
            setattr(mods[parent], leaf, m)
    spec = importlib.util.spec_from_file_location("helper_" + path.stem, path)
    mod = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, mods):
        spec.loader.exec_module(mod)
    return mod


class FakeClient:
    async def _stream_data(self, source, transport):
        if source == "raise":
            raise RuntimeError("切れた")


class Device:
    """決めた順に成功・失敗する機器。ok / cut（黙って途中で終わる）/ raise / teardown（鳴り終わってから失敗）"""

    def __init__(self, mod, plan, played):
        self.mod, self.plan, self.played = mod, plan, played
        self.stream = self
        self.closed = False

    async def stream_file(self, path):
        step = self.plan.pop(0)
        client = FakeClient()
        client.context = types.SimpleNamespace(latency=10, padding_sent=0 if step == "cut" else 10)
        await self.mod.stream_client.StreamClient._stream_data(client, step, None)
        self.played.append(path)
        if step == "teardown":
            raise TimeoutError("no response to TEARDOWN")
        if step == "cut":
            self.played.pop()

    def close(self):
        self.closed = True


class TestAirPlaySend(unittest.TestCase):
    def setUp(self):
        client = type("StreamClient", (FakeClient,), {"_stream_data": FakeClient._stream_data})
        self.mod = load(ROOT / "airplay" / "airplay_send.py", {
            "pyatv": {}, "pyatv.const": {"Protocol": None}, "pyatv.protocols": {},
            "pyatv.protocols.raop": {"open_source": None},
            "pyatv.protocols.raop.audio_source": {"FileSource": object},
            "pyatv.protocols.raop.stream_client": {"StreamClient": client}})
        self.mod.RETRY_WAITS = (0, 0)
        self.played = []
        self.connects = 0

    def run_stream(self, plan, retry=True, back=True):
        async def reconnect():
            self.connects += 1
            return Device(self.mod, plan, self.played) if back else None
        with contextlib.redirect_stderr(io.StringIO()):
            return asyncio.run(self.mod.stream(Device(self.mod, plan, self.played), ["chime", "voice"],
                                               reconnect if retry else None))

    def test_all_sent_on_one_connection(self):
        self.assertTrue(self.run_stream(["ok", "ok"]))
        self.assertEqual((self.played, self.connects), (["chime", "voice"], 0))

    def test_voice_is_sent_after_the_chime_fails_to_close(self):
        self.assertTrue(self.run_stream(["teardown", "ok"]))
        self.assertEqual((self.played, self.connects), (["chime", "voice"], 1))   # チャイムは鳴らし直さない

    def test_no_retry_when_only_the_last_close_fails(self):
        self.assertTrue(self.run_stream(["ok", "teardown"]))
        self.assertEqual(self.connects, 0)

    def test_cut_file_is_sent_again(self):
        for how in ("raise", "cut"):      # 例外が出ない切れ方もある
            self.played.clear()
            self.assertTrue(self.run_stream(["ok", how, "ok"]))
            self.assertEqual(self.played, ["chime", "voice"])

    def test_gives_up(self):
        self.assertFalse(self.run_stream(["ok", "raise", "raise", "raise"]))
        self.assertEqual(self.connects, 2)
        self.assertFalse(self.run_stream(["raise"], back=False))
        self.assertFalse(self.run_stream(["raise"], retry=False))


class TestKeepTail(unittest.TestCase):
    def test_length_counts_every_code(self):
        mod = load(ROOT / "tts" / "qwen_server.py", {
            "mlx": {}, "mlx.core": {}, "numpy": {"ndarray": object}, "soundfile": {},
            "mlx_audio": {}, "mlx_audio.tts": {}, "mlx_audio.tts.utils": {"load_model": None}})
        tok = types.SimpleNamespace(decode_upsample_rate=1920, decode=lambda codes: ("音", [1920 * 7]))
        model = mod.keep_tail(types.SimpleNamespace(speech_tokenizer=tok))
        codes = types.SimpleNamespace(shape=(1, 10, 16))     # 10 個のうち 3 個が 0 番だった
        self.assertEqual(model.speech_tokenizer.decode(codes), ("音", [1920 * 10]))
        plain = types.SimpleNamespace()
        self.assertIs(mod.keep_tail(plain), plain)


if __name__ == "__main__":
    unittest.main()
