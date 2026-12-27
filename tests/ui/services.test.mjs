import { test } from "node:test";
import assert from "node:assert/strict";
import * as s from "../../gateway/ui/services.js";

const flow = (state, more) => ({ name: "flow", title: "Google Flow", state, step: null, steps: null, error: null, todo: [], ...more });

test("every state has its sentence", () => {
  const say = (...a) => s.serviceText(flow(...a));
  assert.equal(say("off"), "Đang tắt.");
  assert.equal(say("installing"), "Đang cài…");
  assert.equal(say("installing", { step: 2, steps: 4 }), "Đang cài, bước 2/4…");
  assert.equal(say("failed", { error: "winget lỗi" }), "Không bật được: winget lỗi.");
  assert.equal(say("failed", { error: { message: "Hết chỗ." } }), "Không bật được: Hết chỗ.");
  assert.equal(say("failed", { error: { code: "install_failed", message: "winget ended" } }), "Không bật được: chưa cài được ego lite.");
  assert.equal(say("failed"), "Không bật được: hub không nói lý do.");
  assert.equal(say("needs_action", { todo: [{ title: "Cài", done: true }, { title: "Đăng nhập Google", done: null }] }), "Đang chạy, còn 1 việc: Đăng nhập Google.");
  assert.equal(say("needs_action"), "Đang chạy, còn việc phải làm tay.");
  assert.equal(say("running"), "Đang chạy.");
  assert.equal(say("external"), "Đang dùng bản bạn tự cài.");
  assert.equal(say("unsupported"), "Máy chủ này chưa dùng được Google Flow.");
  assert.match(say("new_one"), /chưa biết/);
});

test("an account that cannot be used says what to do next", () => {
  const of = (status, more) => s.accountText({ name: "Nhà", status, ...more }, "Trên máy chủ PC-A");
  for (const status of ["not_signed_in", "no_access", "no_credits", "needs_consent", "error"]) assert.ok(of(status)[2], status);
  assert.equal(of("ok")[2], "");
  assert.equal(of(null)[0], "Chưa kiểm");
  assert.match(of("not_signed_in")[2], /^Trên máy chủ PC-A.*“Nhà”.*Kiểm tra/);
  assert.match(of("needs_consent")[2], /I agree, do not show again/);
  assert.match(of("ok", { missing: true })[0], /Không còn/);
});

test("a time of the hub, as seconds or as text", () => {
  assert.equal(s.timeOf(1798000000).getTime(), 1798000000000);
  assert.equal(s.timeOf("2026-12-28T03:00:00Z").getTime(), Date.UTC(2026, 11, 28, 3));
  for (const none of [null, undefined, "", "soon"]) assert.equal(s.timeOf(none), null);
});

test("how often the hub is asked", () => {
  assert.equal(s.pause([flow("installing")], false), 2000);
  assert.equal(s.pause([flow("needs_action")], false), 10000);
  for (const state of ["off", "running", "failed", "external", "unsupported"]) assert.equal(s.pause([flow(state)], false), 0, state);
  assert.equal(s.pause(null, true), 10000);
});

test("only an address of the web becomes a link", () => {
  assert.equal(s.webLink("https://example.com/ego"), "https://example.com/ego");
  for (const bad of ["javascript:alert(1)", "http://example.com", "/x", "", null, undefined]) assert.equal(s.webLink(bad), null);
});
