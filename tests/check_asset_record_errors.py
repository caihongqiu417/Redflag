"""验证损坏的修改记录不会挡住 MCP 查看试改、应用和撤销其他提案。"""
import asyncio
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

from mcp import ClientSession, StdioServerParameters, stdio_client
from check_asset_handoff import ROOT, call

sys.path.insert(0, str(ROOT / "scripts/redflag_mcp"))
import asset_changes


async def check(project):
    tree = "assets/ai/watt.tree.yaml"
    panel = "assets/ui/panel.yaml"
    for folder, asset in (("RedflagForge", tree), ("examples/valve-room", panel)):
        (project / asset).parent.mkdir(parents=True)
        shutil.copyfile(ROOT / folder / asset, project / asset)

    # 留下一笔已写入、尚未复测的修改，不启动游戏。
    edit = dict(asset=tree, field=["Nodes", {"ID": 4}, "Name"], before="收集物资", after="寻找补给")
    trial = asset_changes.propose(project, "改收集动作名", [edit])
    asset_changes.apply(project, trial["id"], trial="baseline", version=trial["version"])
    files = [project / tree, project / panel]
    original = [path.read_bytes() for path in files]

    root = project / "captures/changes"
    broken = {
        "truncated": b'{"id": ',
        "array": b'[]',
        "mismatch": b'{"id":"other"}',
        "incomplete": b'{"id":"incomplete","intent":"resize","state":"proposed"}',
    }
    for change, data in broken.items():
        (root / change).mkdir()
        (root / change / "change.json").write_bytes(data)

    params = StdioServerParameters(command=sys.executable, args=["-B", str(ROOT / "scripts/redflag_mcp/server.py")],
                                   env={**os.environ, "REDFLAG_PROJECT": str(project)})
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        status = (await call(client, "get_capabilities"))["playtest"]
        assert status["pending_trials"] == [dict(change=trial["id"], baseline="baseline", assets=[tree])]
        assert sorted(status["unreadable_changes"]) == sorted(broken)

        font = dict(asset=panel, field=["Elements", {"Text": "prompt"}, "Font"], before=26, after=28)
        proposal = await call(client, "propose_asset_change", intent="调整字号", operations=[font])
        rows = {row["id"]: row for row in (await call(client, "list_asset_changes"))["changes"]}
        assert rows[trial["id"]]["trial"] == "baseline"
        assert rows[proposal["id"]]["state"] == "proposed"
        for change in broken:
            assert rows[change]["error"]
            for tool in ("get_asset_change", "apply_asset_change"):
                result = await client.call_tool(tool, dict(change=change))
                assert result.is_error, result.content
                message = result.content[0].text
                assert change in message or "change.json" in message, message

        saved = await call(client, "apply_asset_change", change=proposal["id"], version=proposal["version"])
        assert b"Font: 28" in (project / panel).read_bytes()
        await call(client, "apply_asset_change", change=proposal["id"], version=saved["version"], undo=True)
        assert [path.read_bytes() for path in files] == original
        for change, data in broken.items():
            assert (root / change / "change.json").read_bytes() == data


if __name__ == "__main__":
    with TemporaryDirectory() as work:
        asyncio.run(check(Path(work).resolve()))
    print("PASS MCP unreadable records, pending trial, independent apply and undo")
