"""MCP サーバーを子プロセスで動かし、実際に JSON-RPC を往復させる。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
MODERN_META = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
               "io.modelcontextprotocol/clientCapabilities": {}}
# エンジンが stdout に書いても、プロトコルが壊れないことを確かめるための起動の仕方
NOISY = """
import os
from koe import engine
original = engine.FakeEngine.synthesize
def noisy(self, *args):
    print("ENGINE-PRINT", flush=True)
    os.write(1, b"ENGINE-FD1\\n")
    original(self, *args)
engine.FakeEngine.synthesize = noisy
from koe import mcp_server
mcp_server.main()
"""


class Server:
    def __init__(self, home: str, command=("-m", "koe.mcp_server")):
        env = {**os.environ, "KOE_ENGINE": "fake", "KOE_HOME": home, "KOE_FAKE_DELAY": "0",
               "PYTHONPATH": str(APP)}
        self.errors = tempfile.TemporaryFile()
        self.process = subprocess.Popen([sys.executable, *command], cwd=home, env=env,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=self.errors)
        self.next_id = 0

    def send(self, data: bytes):
        self.process.stdin.write(data + b"\n")
        self.process.stdin.flush()

    def read(self) -> dict:
        return json.loads(self.process.stdout.readline())

    def request(self, method, params=None) -> dict:
        self.next_id += 1
        message = {"jsonrpc": "2.0", "id": self.next_id, "method": method}
        if params is not None:
            message["params"] = params
        self.send(json.dumps(message, ensure_ascii=False).encode("utf-8"))
        reply = self.read()
        assert reply["id"] == self.next_id, reply
        return reply

    def tool(self, name, /, **arguments):
        result = self.request("tools/call", {"name": name, "arguments": arguments})["result"]
        text = result["content"][0]["text"]
        return result["isError"], text if name == "script_prompt" else json.loads(text)

    def close(self) -> tuple[int, bytes, str]:
        rest, _ = self.process.communicate(timeout=20)
        self.errors.seek(0)
        log = self.errors.read().decode("utf-8", "replace")
        self.errors.close()
        return self.process.returncode, rest, log


class McpTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = temp.name
        self.clip = Path(self.home) / "録音.wav"
        self.clip.write_bytes(b"RIFF-test")

    def start(self, **kwargs) -> Server:
        server = Server(self.home, **kwargs)
        self.addCleanup(lambda: server.process.poll() is None and server.close())
        return server

    def add(self, server, **extra):
        return server.tool("add_voice", **{"name": "わたし", "path": str(self.clip),
                                           "consent": True, **extra})

    def test_handshake_ping_list(self):
        server = self.start()
        result = server.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                               "clientInfo": {"name": "t", "version": "1"}})["result"]
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertIn("tools", result["capabilities"])
        server.send(b'{"jsonrpc":"2.0","method":"notifications/initialized"}')  # 返事はない
        self.assertEqual(server.request("ping")["result"], {})
        tools = server.request("tools/list")["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], [
            "list_voices_and_styles", "speak", "batch_generate", "job_status", "cancel_job",
            "colab_disconnect",
            "script_prompt", "add_voice"])
        code, rest, _ = server.close()
        self.assertEqual((code, rest), (0, b""))

    def test_unknown_version_gets_latest_legacy(self):
        server = self.start()
        result = server.request("initialize", {"protocolVersion": "1999-01-01"})["result"]
        self.assertEqual(result["protocolVersion"], "2025-11-25")

    def test_modern_stateless(self):
        server = self.start()
        found = server.request("server/discover", {"_meta": MODERN_META})["result"]
        self.assertEqual(found["supportedVersions"], ["2026-07-28"])
        self.assertEqual(found["resultType"], "complete")
        listed = server.request("tools/list", {"_meta": MODERN_META})["result"]
        self.assertEqual((listed["resultType"], listed["cacheScope"]), ("complete", "private"))
        old = {**MODERN_META, "io.modelcontextprotocol/protocolVersion": "1900-01-01"}
        error = server.request("tools/list", {"_meta": old})["error"]
        self.assertEqual(error["code"], -32022)
        self.assertEqual(error["data"]["requested"], "1900-01-01")
        self.assertEqual(server.request("server/discover")["error"]["code"], -32602)

    def test_protocol_errors(self):
        server = self.start()
        server.send(b"not json")
        self.assertEqual(server.read()["error"]["code"], -32700)
        server.send(b"[]")
        self.assertEqual(server.read()["error"]["code"], -32600)
        self.assertEqual(server.request("nope/nope")["error"]["code"], -32601)
        unknown = server.request("tools/call", {"name": "call", "arguments": {}})
        self.assertEqual(unknown["error"]["code"], -32602)
        self.assertEqual(server.request("ping")["result"], {})

    def test_voice_speak_and_status(self):
        server = self.start()
        failed, value = self.add(server)
        self.assertFalse(failed, value)
        failed, value = server.tool("list_voices_and_styles")
        self.assertEqual(value["voices"], [{"name": "わたし", "lora": False}])
        self.assertIn("ささやき", value["styles"])
        failed, job = server.tool("speak", text="こんにちは", voice="わたし", wait_seconds=20)
        self.assertFalse(failed, job)
        self.assertEqual((job["status"], job["done"]), ("done", 1))
        self.assertTrue(Path(job["items"][0]["path"]).is_file())
        code, rest, _ = server.close()
        self.assertEqual((code, rest), (0, b""))
        # 立ち上げ直しても、終わった job は確かめられる
        failed, again = self.start().tool("job_status", job_id=job["job_id"])
        self.assertEqual((failed, again["status"]), (False, "done"))

    def test_batch_and_cancel(self):
        server = self.start()
        self.add(server)
        script = {"items": [{"id": "a", "text": "一つ目"}, {"id": "b", "text": "二つ目"}]}
        for form in (script, "```json\n" + json.dumps(script) + "\n```"):
            failed, job = server.tool("batch_generate", script=form, voice="わたし")
            self.assertFalse(failed, job)
            self.assertEqual(job["total"], 2)
            failed, done = server.tool("job_status", job_id=job["job_id"], wait_seconds=20)
            self.assertEqual(done["done"], 2)
        failed, value = server.tool("cancel_job", job_id=job["job_id"])
        self.assertFalse(failed, value)
        failed, value = server.tool("cancel_job", job_id="nothing")
        self.assertTrue(failed)

    def test_tool_errors(self):
        server = self.start()
        failed, value = self.add(server, consent=False)
        self.assertTrue(failed)
        failed, value = self.add(server, consent="true")
        self.assertTrue(failed)
        secret = Path(self.home) / "secret.txt"
        secret.write_text("x", encoding="utf-8")
        failed, value = self.add(server, path=str(secret))
        self.assertTrue(failed)
        failed, value = self.add(server, path="録音.wav")
        self.assertTrue(failed)
        self.assertFalse((Path(self.home) / "voices").exists())

        self.add(server)
        failed, value = self.add(server)
        self.assertTrue(failed, "同じ名前は overwrite なしで消さない")
        failed, value = self.add(server, overwrite=True)
        self.assertFalse(failed, value)
        failed, value = server.tool("batch_generate", voice="わたし",
                                    script='{"items":[{"text":"あ","style":"ない型"}]}')
        self.assertTrue(failed)
        self.assertEqual(value["errors"][0]["line"], 1)
        failed, value = server.tool("speak", text="あ", voice="いない人")
        self.assertTrue(failed)
        failed, value = server.tool("job_status", job_id="../../x")
        self.assertTrue(failed)

    def test_script_prompt(self):
        failed, text = self.start().tool("script_prompt", topic="朝のあいさつ", count=3)
        self.assertFalse(failed)
        self.assertIn("朝のあいさつ", text)

    def test_engine_output_goes_to_stderr(self):
        server = self.start(command=("-c", NOISY))
        self.add(server)
        failed, job = server.tool("speak", text="あ", voice="わたし", wait_seconds=20)
        self.assertEqual(job["status"], "done", job)
        code, rest, log = server.close()
        self.assertEqual(rest, b"")
        self.assertIn("ENGINE-PRINT", log)
        self.assertIn("ENGINE-FD1", log)


if __name__ == "__main__":
    unittest.main()
