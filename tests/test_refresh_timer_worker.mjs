import assert from "node:assert/strict";
import worker, { decide, runOnce } from "../tools/refresh-timer-worker/worker.mjs";

const NOW = Date.parse("2026-12-01T16:17:00Z"); // 2026-12-02 01:17 JST
const mkRes = (status, body) => ({ ok: status >= 200 && status < 300, status, json: async () => body });

// decide(): fail closed, skip when a run exists today (JST), start otherwise
assert.equal(decide(null, NOW).run, false);
assert.equal(decide([{ created_at: "2026-12-01T16:20:00Z", status: "queued" }], NOW).run, false);
assert.equal(decide([{ created_at: "2026-12-01T10:00:00Z", status: "completed", conclusion: "success" }], NOW).run, true);
assert.equal(decide([], NOW).run, true);

// no token -> nothing is called
let calls = 0;
assert.equal((await runOnce({}, NOW, async () => { calls++; })).reason, "token_missing");
assert.equal(calls, 0);

// no run today -> exactly one dispatch to main, token only in the Authorization header
const seen = [];
const ok = async (url, init = {}) => {
  seen.push({ url, method: init.method || "GET", body: init.body, auth: init.headers?.Authorization });
  return url.includes("/dispatches") ? mkRes(204, null) : mkRes(200, { workflow_runs: [] });
};
const r1 = await runOnce({ GH_DISPATCH_TOKEN: "t" }, NOW, ok);
assert.equal(r1.started, true);
assert.equal(seen.filter((s) => s.method === "POST").length, 1);
assert.equal(seen.find((s) => s.method === "POST").body, JSON.stringify({ ref: "main" }));
assert.ok(seen.every((s) => s.auth === "Bearer t"));

// run already exists today -> no POST
const seen2 = [];
const exists = async (url, init = {}) => {
  seen2.push(init.method || "GET");
  return mkRes(200, { workflow_runs: [{ created_at: "2026-12-01T16:18:00Z", status: "in_progress" }] });
};
assert.equal((await runOnce({ GH_DISPATCH_TOKEN: "t" }, NOW, exists)).started, false);
assert.ok(!seen2.includes("POST"));

// list fails (403) or throws -> fail closed, no POST
const seen3 = [];
const denied = async (url, init = {}) => { seen3.push(init.method || "GET"); return mkRes(403, {}); };
assert.equal((await runOnce({ GH_DISPATCH_TOKEN: "t" }, NOW, denied)).reason, "run_list_unavailable");
const boom = async () => { throw new Error("network"); };
assert.equal((await runOnce({ GH_DISPATCH_TOKEN: "t" }, NOW, boom)).started, false);
assert.ok(!seen3.includes("POST"));

// dispatch rejected -> reported, not started
const bad = async (url) => (url.includes("/dispatches") ? mkRes(401, {}) : mkRes(200, { workflow_runs: [] }));
assert.equal((await runOnce({ GH_DISPATCH_TOKEN: "t" }, NOW, bad)).reason, "dispatch_failed:401");

// HTTP route can never trigger anything
assert.equal((await worker.fetch()).status, 404);

console.log("refresh-timer-worker tests: PASS");
