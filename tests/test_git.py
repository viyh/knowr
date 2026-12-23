"""git through its command line."""

from datetime import datetime

from knowr.git import Repo


def test_commits_are_dated_in_the_local_time_zone(tmp_path, pacific):
    repo = Repo(tmp_path / "repo")
    repo.init()
    (tmp_path / "repo" / "a.txt").write_text("a\n")
    repo.commit_all("a")
    offset = datetime.now().astimezone().strftime("%z")
    assert repo.run("log", "-1", "--format=%cI").strip().endswith(f"{offset[:3]}:{offset[3:]}")
