import { test } from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { qr } from "../../gateway/ui/qr.js";

// [text, modules per side, SHA-256 of the rows as "0" and "1"], made with mask 7 by the Python library `qrcode`
// (level L, bytes). The mask is the encoder's to choose, so it is fixed here.
const KNOWN = [
  ["a", 21, "94b395feca9defede7e5c7366f40aed7f6e39c3a8c59e4d244a58c6c832dec33"],
  ["http://ai-hub.local:8131/#key=kkkkkkkkkk", 29, "1cb0bb2418aaac1bb85d582933dd046322de0493860db1d54375c8b5f1c839f0"],
  ["http://ai-hub.loc", 21, "b22b867dba9150ddb90d7ff0ac2b84bdd63d54756e7eb3f833ca6b179ee898ec"],
  ["http://ai-hub.loca", 25, "e2836344a5aa67e94083a556c4571d35946f7817d24716335a2c0d3bb7c3d0d3"],
  ["http://ai-hub.local:8131/#key=Zz", 25, "8b993ad1e55c529e068ba91dadbdc6485f14d54ba986e62949d5e5dcf5f77ca5"],
  ["http://ai-hub.local:8131/#key=Zz9-_%26Zz9-_%26Zz9-_%2", 29, "98a72fc921841ea6237e6a19d0f897ad410217f1dc3e024344245362a4902ec8"],
  ["http://ai-hub.local:8131/#key=Zz9-_%26Zz9-_%26Zz9-_%26", 33, "b2a052bebdcfb40cfcf33b048ef2fdbbefe3038fc3d8c491034ade0f1f21e1ca"],
  ["http://ai-hub.local:8131/#key=Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26", 33, "9ee2aecd09ab764ebd06eb01430f39e5a08c676944b731dd9ea4cc3876084af7"],
  ["http://ai-hub.local:8131/#key=Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-", 37, "d8d9a8b34b939c2c722b4ac20b1719d5c389670ad24d1b950bec68a8009bf5b3"],
  ["http://ai-hub.local:8131/#key=Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_", 41, "b58a24e3638e962a638b1653fc6a92c008ab0e9c51902a331da4cb3b597cf2ad"],
  ["http://ai-hub.local:8131/#key=Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26", 41, "71b9bc5c438fd6b4b95aedb7f19b8e65fba91e7795a92984c6d8b73db340d44d"],
  ["http://ai-hub.local:8131/#key=Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-", 45, "87dbef4e9d8fed15f0df153733729848034f42564c974d1f883418094b4a4bf3"],
  ["http://ai-hub.local:8131/#key=Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_", 49, "89f84299bd5f2528676d59e6183d15fddab44611de5786499c02350a3fbd9d46"],
  ["http://ai-hub.local:8131/#key=Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz", 49, "ef803942102ffc634337e0872b444233a019fbb160d72d46d07f94d1bfcfa589"],
  ["http://ai-hub.local:8131/#key=Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26", 53, "97b8b143b13a54c4042298082e0847006520fb219b50ee7b91ad93286457beb1"],
  ["http://ai-hub.local:8131/#key=Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Z", 57, "7706f2e4423f3c99b0638ecaaa0edc78cdaf021b9d60878fad611a123d82987d"],
  ["http://ai-hub.local:8131/#key=Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Zz9-_%26Z", 57, "ca81a93b32fb7a69c9f49862c343749625dc03f2b350242034b191f7a0c5bcd1"],
  ["http://máy-chủ/é", 25, "457ecd13f798dc116fa8d535dfeb57767c89f4c5f2cc8f86f29699180006ec27"],
];

test("the same modules as another encoder, for every version", () => {
  for (const [text, size, sha] of KNOWN) {
    const rows = qr(text, 7);
    assert.equal(rows.length, size, text);
    assert.ok(rows.every((row) => row.length === size));
    const bits = rows.map((row) => row.map((on) => (on ? "1" : "0")).join("")).join("");
    assert.equal(createHash("sha256").update(bits).digest("hex"), sha, text);
  }
  assert.equal(new Set(KNOWN.map(([, size]) => size)).size, 10);
});

test("a text that does not fit is refused, not cut", () => {
  assert.equal(qr("a".repeat(271)).length, 57);
  assert.throws(() => qr("a".repeat(272)), RangeError);
  assert.throws(() => qr("ế".repeat(100)), RangeError); // bytes count, not letters
});
