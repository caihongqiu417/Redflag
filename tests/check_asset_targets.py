"""通过 MCP 检查改名后提案仍指向同一节点，脚本变量被替换时整笔修改停止。"""
import asyncio
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

from mcp import ClientSession, StdioServerParameters, stdio_client
from check_asset_handoff import ROOT, call
from check_asset_preview import preview


async def check(project):
    tree = "assets/ai/watt.tree.yaml"
    scene = "assets/scenes/Valve.redflag"
    for folder, asset in (("RedflagForge", tree), ("examples/valve-room", scene)):
        (project / asset).parent.mkdir(parents=True)
        shutil.copyfile(ROOT / folder / asset, project / asset)

    fields = ["Entities", {"Entity": 102}, "ScriptComponent", "ScriptFields"]
    edits = [
        dict(asset=tree, field=["Nodes", {"Name": "收集物资"}, "Kind"], before="Action", after="Subtree"),
        dict(asset=scene, field=fields + [{"Type": "Float"}, "Value"], before=2.0, after=3.0),
    ]
    params = StdioServerParameters(command=sys.executable, args=["-B", str(ROOT / "scripts/redflag_mcp/server.py")],
                                   env={**os.environ, "REDFLAG_PROJECT": str(project)})
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        record = await call(client, "propose_asset_change", intent="测试节点类型和行走速度", operations=edits)
        node, speed = record["operations"]
        group, selector, key = node["field"]
        assert group == "Nodes" and str(selector.get("ID")) == "4" and key == "Kind", node
        assert speed["field"][-2:] == [{"Name": "WalkSpeed"}, "Value"], speed

        # 两个节点原本都是 Action。交换名称后，按旧名称会选到 5，按编号仍能找到 4。
        nodes, script = project / tree, project / scene
        source = nodes.read_bytes().decode("utf8")
        swapped = source.replace("收集物资, Action: gather", "分享物资, Action: gather")
        swapped = swapped.replace("分享物资, Action: share", "收集物资, Action: share")
        assert "ID: 4, Kind: Action, Name: 分享物资" in swapped
        assert "ID: 5, Kind: Action, Name: 收集物资" in swapped
        nodes.write_bytes(swapped.encode())
        original = script.read_bytes()

        for action in ("apply", "undo"):
            undo = action == "undo"
            args = dict(change=record["id"], version=record["version"], undo=undo)

            # 新变量恰好与原变量同类型、同值。未找到 WalkSpeed 时，两个文件都要保留。
            before = nodes.read_bytes()
            saved = script.read_bytes()
            other = saved.replace(b"Name: WalkSpeed,", b"Name: TurnSpeed,")
            script.write_bytes(other)
            await preview(client, project, record, action, False)
            rejected = await client.call_tool("apply_asset_change", args)
            assert rejected.is_error and nodes.read_bytes() == before and script.read_bytes() == other

            script.write_bytes(saved)
            await preview(client, project, record, action, True)
            record = await call(client, "apply_asset_change", **args)
            if not undo:
                applied = swapped.replace("ID: 4, Kind: Action", 'ID: 4, Kind: "Subtree"')
                assert applied != swapped and nodes.read_bytes() == applied.encode()
                assert script.read_bytes() == original.replace(b"Value: 2.0", b"Value: 3.0")

                # 撤销前作者又给 4 号节点改名，撤销只恢复节点类型和走速。
                swapped = swapped.replace("分享物资", "递交补给")
                nodes.write_bytes(applied.replace("分享物资", "递交补给").encode())

        assert nodes.read_bytes() == swapped.encode() and script.read_bytes() == original


if __name__ == "__main__":
    with TemporaryDirectory() as work:
        asyncio.run(check(Path(work).resolve()))
    print("PASS MCP node ID after renames, script field replacement, cross-file apply and undo")
