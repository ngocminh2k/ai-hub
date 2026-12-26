import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import shell  # noqa: E402


@pytest.fixture
def bundle(tmp_path):
    made = shell.make_bundle(tmp_path)
    yield made
    (made / "python").unlink()


@pytest.fixture
def start(bundle, tmp_path):
    """start(role, plan={part: words}, ...) -> an App with its own state folder; ended after the test."""
    apps = []

    def go(role="host", *args, plan=None, known=True, state="hồ sơ", window=False, **options):
        folder = tmp_path / state
        folder.mkdir(exist_ok=True)
        if known:
            (folder / "role.txt").write_text(role)
        for name, words in (plan or {}).items():
            (folder / f"{name}.txt").write_text(words)
        apps.append(shell.App(bundle, folder, *([] if window else ["--headless", "--role", role]), *args, **options))
        return apps[-1]
    yield go
    for app in apps:
        app.close()
