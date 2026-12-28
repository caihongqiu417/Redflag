"""从 MCP 预览应用和撤销，逐份核对维修站行为树与维修间界面的实际写入结果。"""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

from mcp import ClientSession, StdioServerParameters, stdio_client
from check_asset_handoff import ROOT, call


def snapshot(project):
    # 连同写入锁、恢复日志和快照目录一起核对，避免预览触发保存流程。
    return {p: (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None) for p in project.rglob("*")}


async def preview(client, project, record, action, ready):
    before = snapshot(project)
    view = await call(client, "get_asset_change", change=record["id"], preview=True)
    assert snapshot(project) == before
    result = view.pop("preview")
    assert view == record and result["action"] == action
    assert result["ready"] is ready and result["message"], result
    if not ready:
        assert result["files"] == []
    return result


async def check(project):
    tree = "assets/ai/watt.tree.yaml"
    panel = "assets/ui/panel.yaml"
    for folder, asset in (("RedflagForge", tree), ("examples/valve-room", panel)):
        (project / asset).parent.mkdir(parents=True)
        shutil.copyfile(ROOT / folder / asset, project / asset)

    edits = [
        dict(asset=tree, field=["Nodes", {"ID": 4}, "Name"], before="收集物资", after="寻找补给"),
        dict(asset=panel, field=["Elements", {"Text": "prompt"}, "Font"], before=26, after=28),
    ]
    params = StdioServerParameters(command=sys.executable, args=["-B", str(ROOT / "scripts/redflag_mcp/server.py")],
                                   env={**os.environ, "REDFLAG_PROJECT": str(project)})
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        record = await call(client, "propose_asset_change", intent="调整收集提示", operations=edits)
        change = record["id"]
        assert await call(client, "get_asset_change", change=change) == record

        # 另一次写入尚未结束。预览应提示等待，保留日志，且不会创建写入锁。
        root = project / "captures/changes"
        journal = root / "pending.json"
        journal.write_text(json.dumps(dict(id=change, next="applied", attempted=0, assets=[tree, panel])), encoding="utf8")
        blocked = await preview(client, project, record, "apply", False)
        assert "pending.json" in blocked["message"]
        assert not (root / ".writer").exists()
        journal.unlink()

        # 作者在另一个节点改了名字。预览之后若又改了同一处字号，正式保存必须拒绝。
        path = project / tree
        original = path.read_bytes().replace("分享物资".encode(), "分发物资".encode())
        assert original != path.read_bytes()
        path.write_bytes(original)
        for action, size in (("apply", 26), ("undo", 28)):
            font = project / panel
            source = font.read_bytes()
            plan = await preview(client, project, record, action, True)
            files = {item["asset"]: item for item in plan["files"]}
            assert set(files) == {tree, panel}
            for asset, row in files.items():
                assert row["before_sha256"] == hashlib.sha256((project / asset).read_bytes()).hexdigest()

            font.write_bytes(source.replace(f"Font: {size}".encode(), b"Font: 32"))
            args = dict(change=change, version=record["version"], undo=action == "undo")
            rejected = await client.call_tool("apply_asset_change", args)
            assert rejected.is_error, rejected.content
            conflict = await preview(client, project, record, action, False)
            for message in (rejected.content[0].text, conflict["message"]):
                assert all(part in message for part in ("panel.yaml", "prompt", "Font", str(size), "32")), message
            assert b"Font: 32" in font.read_bytes()
            assert files[tree]["before_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()

            font.write_bytes(source)
            record = await call(client, "apply_asset_change", **args)
            for asset, row in files.items():
                assert row["after_sha256"] == hashlib.sha256((project / asset).read_bytes()).hexdigest()
            if action == "apply":
                path.write_bytes(path.read_bytes() + b"\n# author\n")

        assert path.read_bytes() == original + b"\n# author\n"
        assert b"Font: 26" in font.read_bytes()


if __name__ == "__main__":
    with TemporaryDirectory() as work:
        asyncio.run(check(Path(work).resolve()))
    print("PASS MCP read-only preview, pending journal, live conflicts, exact apply and undo")
