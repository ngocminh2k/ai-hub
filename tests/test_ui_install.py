"""add-model-install tasks 5.1 and 5.2: from a pasted link to a chat, in a real browser. Real router, registry and
workers (tests/test_install.py), a fake Hugging Face; the browser half is tests/ui/drive.py."""
import json

import pytest

from test_fetch import COMMIT, hf_server  # noqa: F401 (hf_server is a fixture)
from test_install import ADMIN, DATA, FILE, half_way, hub  # noqa: F401 (hub is a fixture)
from test_ui_browser import drive
import router


@pytest.fixture
def rig(hub, monkeypatch):  # noqa: F811
    monkeypatch.setattr(router, "_muse_cache", None)
    return hub


def test_from_a_link_to_a_chat(rig):
    """Cài xong; Máy không có GPU; Lần cài đầu trên một máy; Máy giữ model bị tắt"""
    rig.publish(files={FILE: DATA, "tiny-Q8_0.gguf": b"y" * 400_000})
    a, b = rig.machine("PC-A"), rig.machine("PC-B")
    first = min(a, b, key=lambda m: m.id)  # two alike: the hub takes the first id
    if first is b:
        a, b = b, a
        for m, name in ((a, "PC-A"), (b, "PC-B")):
            assert rig.ask("PATCH", f"/v1/admin/machines/{m.id}", {"name": name})[0] == 200
            rig.until(lambda: m.row()["name"] == name)
    b.hold("verify")
    b.hold("test")
    drive("install_a_link", rig, rig=rig, b=b, ADMIN=ADMIN)


def test_an_install_that_goes_wrong(rig):
    """Ổ đĩa đầy khi đang tải; Chạy thử hỏng; Máy hoặc mạng ngắt giữa chừng"""
    a, half = rig.machine(), half_way(rig)
    rig.publish("org/broken-GGUF", files={"broken-Q4_0.gguf": b"exit"})
    (a.home / "free").write_text("1000")
    drive("goes_wrong", rig, rig=rig, a=a, half=half)


def test_moving_and_removing(rig):
    """Chuyển máy; Máy mới hỏng khi đang chuyển; Trang cũ trên một máy khác; Gỡ model"""
    a = rig.machine("PC-A")
    rig.install()
    rig.ready()
    b = rig.machine("PC-B")
    (b.home / "free").write_text("1000")
    drive("move_and_remove", rig, rig=rig, a=a, b=b)


def test_what_cannot_be_installed(rig):
    """Link sai; Hugging Face không trả lời; Loại chưa hỗ trợ; Model đòi chạy code riêng; Chưa có token; Giấy phép"""
    a = rig.machine()
    rig.install()
    rig.ready()

    def model(repo, files=None, status=200, **more):
        body = {**rig.publish(repo, files=files or {f"{repo[4:-5]}-Q4_0.gguf": b"z" * 1000}), **more}
        for rev in ("main", COMMIT):
            rig.fake.routes["huggingface.co", f"/api/models/{repo}/revision/{rev}?blobs=true"] = (
                status, {}, json.dumps(body).encode())
    weights = {"model.safetensors": b"w" * 1000}
    model("org/nc-GGUF", cardData={"license": "cc-by-nc-4.0"})
    model("org/unsaid-GGUF", cardData={})
    model("org/gated-GGUF", gated="auto")
    model("org/limited", weights, status=429)
    model("org/down", weights, status=500)
    model("org/painter", weights, config={"model_type": "painter"})
    model("org/coder", weights, config={"model_type": "coder", "auto_map": {"AutoModel": "x.Y"}})
    model("org/native", weights, config={"model_type": "qwen3", "architectures": ["Qwen3ForCausalLM"]})
    rig.fake.routes["huggingface.co", "/api/models?filter=base_model:quantized:org/native&filter=gguf&sort=downloads"
                    "&limit=10"] = 200, {}, json.dumps([{"id": "org/tiny-GGUF"}]).encode()

    def settle(what):
        assert rig.ask("PATCH", f"/v1/admin/machines/{a.id}", {"accept_installs": False})[0] == 200
        rig.until(lambda: not a.row()["accept_installs"])
    drive("refusals", rig, rig=rig, settle=settle)
