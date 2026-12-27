import { test } from "node:test";
import assert from "node:assert/strict";
import * as t from "../../gateway/ui/try.js";

const stream = 'data: {"choices":[{"delta":{"content":"Xin "}}]}\r\n\r\n: ping\n\ndata: {"choices":[{"delta":{"content":"chào"},"finish_reason":null}]}\n\ndata: {"choices":[]}\n\ndata: [DONE]';

test("SSE survives any chunk split", () => {
  for (let size = 1; size <= stream.length; size++) {
    const seen = [];
    const parser = t.sseParser((d) => seen.push(t.chatEvent(d)));
    for (let i = 0; i < stream.length; i += size) parser.push(stream.slice(i, i + size));
    parser.flush();
    assert.equal(seen.map((e) => e.text || "").join(""), "Xin chào", `chunk ${size}`);
    assert.equal(seen.at(-1).done, true);
  }
});

test("stream errors and finish_reason", () => {
  assert.equal(t.chatEvent('{"error":{"message":"het han muc"}}').error, "het han muc");
  assert.equal(t.chatEvent('{"error":"x"}').error, "x");
  assert.equal(t.chatEvent('{"choices":[{"delta":{},"finish_reason":"stop"}]}').done, true);
  assert.equal(t.chatEvent('{"choices":[{"delta":{},"finish_reason":"length"}]}').cut, true);
  assert.deepEqual(t.chatEvent("not json"), {});
  const seen = [];
  t.sseParser((d) => seen.push(d)).push('{"error":{"message":"raw"}}\n');
  assert.equal(seen.length, 1);
});

test("cut or empty answers are not reported as finished", () => {
  assert.deepEqual(t.chatOutcome("xin", false), { ok: true, message: "Đã trả lời xong." });
  for (const [text, cut, said] of [["half", true, /bị cắt vì hết giới hạn độ dài/], ["", true, /không trả chữ nào.*giới hạn độ dài/], [" \n", false, /không trả chữ nào/]]) {
    const outcome = t.chatOutcome(text, cut);
    assert.equal(outcome.ok, false);
    assert.match(outcome.message, said);
  }
});

test("chat keeps a system message and the last 20 turns", () => {
  const history = Array.from({ length: 30 }, (_, i) => ({ role: "user", content: String(i) }));
  const body = t.chatBody("cx/a", history);
  assert.equal(body.messages.length, 21);
  assert.equal(body.messages[0].role, "system");
  assert.equal(body.messages.at(-1).content, "29");
});

test("hub errors are shown with Retry-After", () => {
  assert.match(t.errorText(429, '{"error":{"message":"busy"}}', "30"), /429: busy.*30 giây/);
  assert.match(t.errorText(422, '{"error":"sai"}', null), /^Lỗi 422: sai$/);
  assert.match(t.errorText(502, "<html>", null), /502: <html>/);
});

test("image request", () => {
  assert.deepEqual(t.imageRequest("muse-image", "a", "1:1"), { path: "/v1/images/tasks", body: { model: "muse-image", prompt: "a", aspect_ratio: "1:1" } });
  assert.equal(t.imageRequest("flow-image", "a", "").path, "/v1/images/generations");
  assert.deepEqual(t.imageRequest("cx/gpt-image-2", "a", "1:1").body, { model: "cx/gpt-image-2", prompt: "a" });
});

test("video limits per model", () => {
  assert.equal(t.videoRequest("muse-video", "a", "30", "21:9", "").duration, 30);
  assert.equal("resolution" in t.videoRequest("muse-video", "a", "6", "16:9", ""), false);
  assert.equal(t.videoRequest("flow-video", "a", "10", "9:16", "360p").resolution, "360p");
  for (const [model, seconds] of [["muse-video", "3"], ["muse-video", "31"], ["flow-video", "11"], ["flow-video", "4.5"], ["flow-video", ""]])
    assert.throws(() => t.videoRequest(model, "a", seconds, "16:9", "720p"));
});

test("decision: noul, choice, one choice refused", () => {
  assert.equal(t.decisionRequest("s", "q?", "").questions.q.type, "noul");
  assert.deepEqual(t.decisionRequest("", "q?", "a\n\n b \na").questions.q.criteria, { a: "a", b: "b" });
  assert.equal("state" in t.decisionRequest(" ", "q?", ""), false);
  assert.throws(() => t.decisionRequest("s", "q?", "a\n"), /hai lựa chọn/);
  assert.throws(() => t.decisionRequest("s", " ", ""));
  assert.equal(t.decisionRows({ type: "noul", noul: 0.75 })[1].value, 0.25);
  assert.equal(t.decisionRows({ type: "choice", probabilities: { a: 0.1, b: 0.9 } })[0].name, "b");
  assert.equal(t.percent(0.8862), "88,6%");
});

test("audio files and settings", () => {
  assert.equal(t.audioFileProblem("muq-eval", "a.MP3", 10), "");
  assert.match(t.audioFileProblem("muq-eval", "a.txt", 10), /không nhận/);
  assert.match(t.audioFileProblem("muq-eval", "a.wav", 200 * 1024 * 1024 + 1), /200 MB/);
  assert.match(t.audioFileProblem("audiobox", "a.m4a", 1), /không đọc được/);
  assert.equal(t.audioFileProblem("clap-mood", "a.m4a", 1), "");
  assert.deepEqual(t.musicInput("clap-mood", "sad\nhappy"), { labels: ["sad", "happy"] });
  assert.deepEqual(t.musicInput("clap-mood", ""), {});
  assert.equal(t.musicInput("moss-music", "Describe").max_new_tokens, 1024);
  assert.throws(() => t.musicInput("moss-music", " "));
  assert.deepEqual(t.musicInput("muq-eval", "x"), {});
});

test("music summary", () => {
  assert.equal(t.musicSummary("muq-eval", { scores: { MI: 3.814, TA: 3 } }).rows.length, 1);
  assert.equal(t.musicSummary("audiobox", { scores: { production_quality: 8.33 } }).rows[0].value, "8,33");
  assert.equal(t.musicSummary("music2emotion", { emotion: { valence: 7, arousal: 6, predicted_moods: [] } }).rows.length, 2);
  assert.equal(t.musicSummary("clap-mood", { top: "a", tags: [{ label: "a", score: 0.8 }] }).rows[0].bar, 0.8);
  assert.equal(t.musicSummary("moss-music", { text: "t" }).text, "t");
  assert.deepEqual(t.musicSummary("new-model", { x: 1 }), { rows: [], text: "" });
});

test("only hub media and built data URLs become sources", () => {
  const origin = "http://hub:8131";
  assert.equal(t.mediaPath("http://hub:8131/v1/media/a.webp", origin), "/v1/media/a.webp");
  // Máy chủ trong link bị bỏ: chỉ đường dẫn được dùng, tải từ địa chỉ của trang.
  for (const other of ["http://ai-hub.local:8131/v1/media/a_b-1.mp4", "https://evil/v1/media/a_b-1.mp4?x=1", "//evil/v1/media/a_b-1.mp4"])
    assert.equal(t.mediaPath(other, origin), "/v1/media/a_b-1.mp4", other);
  for (const bad of ["javascript:alert(1)", "javascript:/v1/media/a", "data:text/html,x", "/v1/media/../models", "http://evil/v1/media/%2e%2e",
    "http://evil/v1/media/a/b", "http://evil/v1/media/a%2Fb", "http://evil/v1/media/", "http://evil/x/v1/media/a", "", undefined])
    assert.equal(t.mediaPath(bad, origin), null, String(bad));
  assert.equal(t.imageData("/9j/AAAA").ext, "jpg");
  assert.equal(t.imageData('x" onerror="'), null);
});

test("saved tasks ignore junk", () => {
  assert.deepEqual(t.readPending("{bad"), []);
  assert.deepEqual(t.readPending('{"a":1}'), []);
  assert.equal(t.readPending('[null,{"id":"a","kind":"video"},{"id":"b","kind":"toString"}]').length, 1);
  assert.equal(t.PENDING, "aihub.pending");
});

test("Google Flow of the hub: what happened, and whether credit may be gone", () => {
  const raw = (reason, message = "x") => JSON.stringify({ error: { reason, message } });
  assert.match(t.errorText(429, raw("busy"), "30", "", true), /chưa tạo gì/);
  assert.match(t.errorText(504, raw("timeout", "Timed out"), null, "", true), /trước khi gửi lại\. Hub ghi lại: Timed out$/);
  assert.match(t.errorText(504, raw("not_started", "Timed out"), null, "", true), /chưa tạo gì, gửi lại được\. Hub ghi lại: Timed out$/);
  assert.match(t.errorText(429, raw("busy"), "30"), /Model đang bận/); // of a model on a machine
  assert.equal(t.errorText(502, '{"error":{"message":"old"}}', null, "", true), "Lỗi 502: old"); // of a Flow the owner installed
  assert.equal(t.flowText("toString"), "");
});
