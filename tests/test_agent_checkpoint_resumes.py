"""Checkpoint 简历快照与恢复。"""

from agent_runtime.checkpoints.resume_snapshot import collect_resumes, restore_resumes


class FakeTools:
    def __init__(self):
        self.resumes = {1: {"id": 1, "title": "A", "content": "a"}}
        self.calls = []

    async def __call__(self, name, arguments, token, url):
        self.calls.append((name, arguments))
        if name == "list_resumes":
            return True, [{"id": 1, "title": "A"}]
        if name == "get_resume":
            item = self.resumes.get(arguments["resume_id"])
            return (True, item) if item else (False, "不存在")
        if name == "save_resume":
            item = {"id": 99, "title": arguments["title"], "content": arguments["content"]}
            return True, item
        if name == "delete_resume":
            self.resumes.pop(arguments["resume_id"], None)
            return True, {"id": arguments["resume_id"]}
        return False, "unknown"


async def test_collect_all_and_restore():
    tools = FakeTools()
    snapshots = await collect_resumes(tools, "token", "http://bridge")
    assert snapshots == [{"id": 1, "title": "A", "content": "a"}]

    result = await restore_resumes(
        tools,
        "token",
        "http://bridge",
        snapshots=snapshots,
        created_ids=[7],
    )
    assert result == {"deleted": 1, "restored": 1}
    assert ("delete_resume", {"resume_id": 7}) in tools.calls
    assert ("save_resume", {"title": "A", "content": "a"}) in tools.calls


async def test_collect_specific_ids_skips_missing():
    tools = FakeTools()
    snapshots = await collect_resumes(tools, "token", "http://bridge", resume_ids=[1, 2])
    assert snapshots == [{"id": 1, "title": "A", "content": "a"}]
