import json
import subprocess

import pytest

from tools import source_snapshot


def test_source_delivery_uses_working_bytes_and_untracked_files_and_detects_omissions(tmp_path, monkeypatch):
    root = tmp_path / "work"
    root.mkdir()
    for key in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(key, raising=False)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)

    def write(name, content="fixture"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    # Only this disposable fixture repository has an index.
    write("app/backend/main.py", "old")
    removed = write("app/frontend/removed.ts")
    subprocess.run(["git", "add", "--", "app"], cwd=root, check=True)
    removed.unlink()
    extra = "app/tests/新增 测试.py"
    expected = source_snapshot.REQUIRED | {extra}
    for name in expected:
        write(name, "working")
    for name in source_snapshot.TEST_SAMPLES:
        write(name, "historical")
    for name in ("app/.local/state.py", "app/node_modules/a.js", "app/frontend/dist/app.js",
                 "app/backend/credentials.json", "app/frontend/src/pages/auth/passwords.json",
                 "app/tmp-fix.py", "app/runtime.sqlite3", "app/.env"):
        write(name)

    output = tmp_path / "delivery"
    result = source_snapshot.create(root, output)
    assert source_snapshot.verify(output) == result
    manifest = json.loads((output / source_snapshot.MANIFEST).read_bytes())
    assert set(manifest["files"]) == expected
    regression = tmp_path / "local-regression"
    source_snapshot.create(root, regression, with_test_samples=True)
    assert source_snapshot.verify(regression, against=root)["file_count"] == len(expected | source_snapshot.TEST_SAMPLES)
    assert not (output / "Spec Source/Bin").exists()
    assert (output / "app/backend/main.py").read_text(encoding="utf-8") == "working"
    write(extra, "later")
    with pytest.raises(ValueError, match="working tree"):
        source_snapshot.verify(output, against=root)
    (output / extra).unlink()
    with pytest.raises(ValueError, match="新增 测试"):
        source_snapshot.verify(output)
    (output / "app/backend/desktop_login.py").unlink()
    with pytest.raises(ValueError, match="desktop_login"):
        source_snapshot.verify(output)
