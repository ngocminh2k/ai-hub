import { test } from "node:test";
import assert from "node:assert/strict";
import * as l from "../../gateway/ui/lib.js";

const A = "a".repeat(28) + "0001", B = "b".repeat(28) + "0002";
const on = (machine_id, machine, extra) => ({ machine, machine_id, state: "ready", device: "cuda", age: 1, ...extra });
const close = (got, wanted) => assert.ok(Math.abs(got - wanted) < 1e-9, `${got} is not ${wanted}`);

test("models go to their machine by id, by name only when that is safe", () => {
  const two = [{ id: A, name: "PC" }, { id: B, name: "PC" }];
  const list = l.shelf(two, [{ id: "m", kind: "chat", machines: [on(B, "PC")] }]);
  assert.deepEqual(list.map((m) => [m.label, m.models.length]), [["PC (0001)", 0], ["PC (0002)", 1]]);
  const old = { id: "m", kind: "chat", machines: [on(undefined, "PC")] };
  assert.equal(l.shelf([two[0]], [old])[0].models[0].name, "m");
  const unsure = l.shelf(two, [old]); // two of that name: not put on either
  assert.deepEqual(unsure.map((m) => m.models.length), [0, 0, 1]);
  assert.equal(unsure[2].old, true);
});

test("a hub without a list of machines still shows those of the models", () => {
  const models = [{ id: "x", machines: [on(undefined, "PC", { vram_total_mb: 100, vram_free_mb: 40 })] },
    { id: "y", machines: [on(undefined, "Mac", { state: "offline", reason: "no_heartbeat", age: 90 })] }, { id: "cloud" }];
  const [pc, mac, ...rest] = l.shelf(null, models);
  assert.deepEqual([pc.label, pc.online, pc.gpu.free_mb, rest.length], ["PC", true, 40, 0]);
  assert.deepEqual([mac.online, mac.age], [false, 90]);
});

test("the empty part of a rail is the memory that is free", () => {
  const m = (vram_mb, extra) => ({ name: "m", state: "ready", device: "cuda", vram_mb, ...extra });
  const half = l.rail({ gpu: { total_mb: 100, free_mb: 40 }, models: [m(50)] });
  close(half.blocks[0].share, 0.5);
  close(half.other, 0.1);
  assert.equal(half.rest, "Phần mềm khác");
  const less = l.rail({ gpu: { total_mb: 100, free_mb: 80 }, models: [m(30), m(10)] }); // uses less than it declares
  close(less.blocks.reduce((n, b) => n + b.share, 0), 0.2);
  assert.equal(less.other, 0);
});

test("a number nobody gave is not drawn", () => {
  const model = { name: "m", state: "ready", device: "cuda" };
  const unknown = l.rail({ gpu: { total_mb: 100, free_mb: 40 }, models: [model] });
  assert.deepEqual([unknown.blocks.length, unknown.beside.length], [0, 1]);
  assert.equal(unknown.rest, "Phần mềm khác và model chưa rõ cỡ"); // its memory is in there
  close(unknown.other, 0.6);
  assert.equal(l.rail({ gpu: { total_mb: 100 }, models: [{ ...model, vram_mb: 20 }] }).other, 0);
  assert.equal(l.rail({ gpu: null, models: [{ ...model, vram_mb: 20 }] }).blocks.length, 0);
  assert.equal(l.rail({ gpu: { total_mb: 100 }, models: [{ ...model, vram_mb: 20, device: "cpu" }] }).beside.length, 1);
  assert.equal(l.rail({ gpu: { total_mb: 100 }, models: [{ ...model, vram_mb: 20, state: "loadable" }] }).blocks.length, 0);
});

test("a login link carries any key there and back", () => {
  for (const key of ["abc", "a+b/c=&#%25"]) assert.equal(l.keyOf(new URL(l.loginLink("http://hub:8131", key)).hash), key);
  assert.equal(l.keyOf("#key="), "");
  assert.equal(l.keyOf("#key=%zz"), "%zz");
  for (const other of ["", "#model", "#keys=1"]) assert.equal(l.keyOf(other), null);
});

test("Tailscale addresses are told from LAN ones", () => {
  for (const host of ["100.64.0.1", "100.127.255.1", "pc.tail1234.ts.net"]) assert.equal(l.via(host), "Tailscale", host);
  for (const host of ["192.168.1.30", "100.63.0.1", "100.128.0.1", "ai-hub.local"]) assert.equal(l.via(host), "LAN", host);
});

test("the place in the line, without a guess", () => {
  assert.equal(l.queueText({ state: "waiting", ahead: 2, wait_seconds: 40 }), "Còn 2 việc đứng trước, khoảng 40 giây nữa.");
  assert.equal(l.queueText({ state: "waiting", ahead: 2, wait_seconds: null }), "Còn 2 việc đứng trước.");
  assert.equal(l.queueText({ state: "waiting", ahead: 0, wait_seconds: 0 }), "Sắp tới lượt.");
  assert.equal(l.queueText({ state: "running" }), "Đang chạy trên máy…");
  for (const silent of [undefined, {}, { state: "waiting" }]) assert.equal(l.queueText(silent), "");
});
