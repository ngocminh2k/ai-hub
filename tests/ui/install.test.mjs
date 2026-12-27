import { test } from "node:test";
import assert from "node:assert/strict";
import * as i from "../../gateway/ui/install.js";
import { size } from "../../gateway/ui/lib.js";
import { errorText } from "../../gateway/ui/try.js";

const A = { id: "a", name: "PC-A", online: true };
const m = (state, more) => ({ state, machine: A, bytes_done: 21e8, bytes_total: 5e9, runner_bytes: 0, error: null, ...more });
const err = (code, message = "") => ({ code, message });

test("every state has its sentence", () => {
  const say = (...a) => i.progressText(...a);
  assert.equal(say(m("pending")), "Đang chờ PC-A bắt đầu…");
  assert.equal(say(m("downloading")), "Đang tải 42% (2,1 GB / 5,0 GB) trên PC-A");
  assert.equal(say(m("downloading"), { left: 600 }), "Đang tải 42% (2,1 GB / 5,0 GB) trên PC-A, còn khoảng 10 phút");
  assert.equal(say(m("downloading", { error: err("network", "x") })), "Mạng đang lỗi, PC-A tự thử lại. Đã tải 42%.");
  assert.equal(say(m("preparing")), "Đang chuẩn bị trên PC-A…");
  assert.equal(say(m("testing")), "Đang chạy thử trên PC-A…");
  assert.equal(say(m("testing", { error: err("out_of_memory", "waiting for memory: 6000 MB needed, 100 MB free") })), "Đang chờ PC-A trống bộ nhớ để chạy thử…");
  assert.equal(say(m("ready")), "Sẵn sàng trên PC-A.");
  assert.equal(say(m("failed", { error: err("disk_full", "3072 MB more free disk space is needed") })), "Cài hỏng: ổ đĩa của PC-A còn thiếu 3,0 GB.");
  assert.equal(say(m("downloading", { machine: { ...A, online: false } })), "PC-A đang tắt. Bật máy đó lại là cài tiếp.");
});

test("the program that runs models is named while it is what is being fetched", () => {
  const first = { runner_bytes: 8e8 }; // of the 5,0 GB
  assert.match(i.progressText(m("downloading", { ...first, bytes_done: 4e8 })), /^Đang tải bộ chạy model 8% /);
  assert.match(i.progressText(m("downloading", { ...first, bytes_done: 9e8 })), /^Đang tải 18% /);
  assert.match(i.progressText(m("downloading", { bytes_done: 0 })), /^Đang tải 0% /);
});

test("each error of docs/API.md says what is wrong, an unknown one too", () => {
  const said = ["disk_full", "network", "hash_mismatch", "gated", "gone", "unsafe_file", "tool", "env", "load_failed",
    "out_of_memory", "test_failed"].map((code) => i.whyFailed(err(code), "PC-A"));
  assert.equal(new Set(said).size, said.length);
  for (const text of said) assert.doesNotMatch(text, /không nói rõ|undefined|NaN/);
  assert.equal(i.whyFailed(err("out_of_memory", "6144 MB estimated, 1024 MB were free"), "PC-A"), "PC-A không đủ bộ nhớ: cần 6,0 GB, còn 1,0 GB");
  assert.equal(i.whyFailed(err("new_code"), "PC-A"), "máy không nói rõ lý do");
  assert.equal(i.whyFailed(null, "PC-A"), "máy không nói rõ lý do");
});

test("a file gets the name that the hub gives it", () => { // hub/hf.py _name, tests/test_hf.py
  assert.equal(i.nameOf("Qwen3-8B-Q4_K_M.gguf"), "qwen3-8b-q4-k-m");
  assert.equal(i.nameOf("sub/Big.Model-Q8_0-00001-of-00003.GGUF"), "big-model-q8-0");
  assert.equal(i.nameOf("x".repeat(47) + "--long.gguf"), "x".repeat(47));
});

test("how a version fits a machine", () => {
  const row = (more) => ({ id: "a", eligible: true, reason: null, need_mb: 9728, have_mb: 16384, cpu: false, ...more });
  assert.deepEqual(i.fitOf(row(), 9728, 10000), { ok: true, beside: true, text: "Vừa, chạy cùng lúc với model đang có" });
  assert.deepEqual(i.fitOf(row(), 9728, 9000), { ok: true, beside: false, text: "Vừa, nhưng phải thay phiên với model đang có" });
  assert.equal(i.fitOf(row({ cpu: true }), 9728).text, "Vừa, nhưng chạy bằng CPU nên chậm hơn nhiều");
  assert.equal(i.fitOf(row({ eligible: false, reason: "vram", have_mb: 8192 }), 9728).text, "Thiếu 1,5 GB bộ nhớ: cần 9,5 GB, có 8,0 GB.");
  for (const reason of ["offline", "pair_again", "old_worker", "duplicate_machine", "installs_off", "gpu_type", "vram", "disk"])
    assert.doesNotMatch(i.fitOf(row({ eligible: false, reason }), 1).text, /không đủ điều kiện/, reason);
  assert.equal(i.fitOf(row({ eligible: false, reason: "new_one" }), 1).text, "Máy này không đủ điều kiện.");
});

test("sizes and percent", () => {
  assert.deepEqual([size(5e9), size(3e5), size(99e6)], ["5,0 GB", "0,3 MB", "99,0 MB"]);
  assert.deepEqual([i.percent(1, 0), i.percent(4999, 5000), i.percent(6, 5)], [0, 99, 100]);
});

test("a chat with a model of the hub that does not work says what to do", () => {
  const said = (reason, after, asleep) => errorText(503, JSON.stringify({ error: { reason, message: "english" } }), after, asleep);
  assert.equal(said("busy", "10"), "Model đang bận, thử lại sau 10 giây.");
  assert.equal(said("line_full", "30"), "Quá nhiều việc đang chờ model này, thử lại sau 30 giây.");
  assert.equal(said("model_offline", null, "PC-A đang tắt nên model này chưa dùng được."), "PC-A đang tắt nên model này chưa dùng được.");
  for (const reason of ["load_failed", "model_failed", "machine_lost", "stopping"]) assert.doesNotMatch(said(reason), /english|undefined|null/);
});
