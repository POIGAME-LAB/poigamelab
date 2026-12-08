// POIGAME LAB daily refresh timer (Cloudflare Worker, Cron Trigger only).
//
// GitHub's own `schedule:` trigger is delayed by 6-14 hours on this repository, so the
// 01:17 JST refresh arrives too late for the morning guide routine. This Worker only
// *starts* the existing "Refresh comparison offers (API-free)" workflow via
// workflow_dispatch. It fetches no point sites and writes no data itself.
//
// Safety:
// - Skips when a refresh run was already created today (JST), so a late GitHub schedule
//   run or a second retry cron never causes a double refresh.
// - Fails closed: if the run list cannot be read, it does not start anything.
// - The GitHub token is a Worker secret (GH_DISPATCH_TOKEN); it is never logged.
// - No HTTP route can trigger it; fetch() always answers 404.

const REPO = "POIGAME-LAB/poigamelab";
const WORKFLOW = "refresh-verified-offers.yml";
const REF = "main";
const API = "https://api.github.com";
const JST_OFFSET_MS = 9 * 60 * 60 * 1000;

function jstDate(value) {
  const t = Date.parse(value);
  if (Number.isNaN(t)) return null;
  return new Date(t + JST_OFFSET_MS).toISOString().slice(0, 10);
}

export function decide(runs, now) {
  if (!Array.isArray(runs)) return { run: false, reason: "run_list_unavailable" };
  const today = jstDate(new Date(now).toISOString());
  for (const run of runs) {
    if (run && jstDate(run.created_at) === today) {
      return { run: false, reason: `refresh_run_exists_today:${run.status}:${run.conclusion || ""}` };
    }
  }
  return { run: true, reason: "no_refresh_today" };
}

function headers(token) {
  return {
    Authorization: `Bearer ${token}`,
    Accept: "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "poigamelab-refresh-timer",
  };
}

export async function runOnce(env, now = Date.now(), fetchImpl = fetch) {
  if (!env || !env.GH_DISPATCH_TOKEN) return { started: false, reason: "token_missing" };
  const listUrl = `${API}/repos/${REPO}/actions/workflows/${WORKFLOW}/runs?per_page=10`;
  let runs = null;
  try {
    const res = await fetchImpl(listUrl, { headers: headers(env.GH_DISPATCH_TOKEN) });
    if (res.ok) runs = (await res.json()).workflow_runs;
  } catch (_) {
    runs = null;
  }
  const decision = decide(runs, now);
  if (!decision.run) return { started: false, reason: decision.reason };

  const res = await fetchImpl(`${API}/repos/${REPO}/actions/workflows/${WORKFLOW}/dispatches`, {
    method: "POST",
    headers: { ...headers(env.GH_DISPATCH_TOKEN), "Content-Type": "application/json" },
    body: JSON.stringify({ ref: REF }),
  });
  if (res.status !== 204) return { started: false, reason: `dispatch_failed:${res.status}` };
  return { started: true, reason: decision.reason };
}

export default {
  async scheduled(_event, env, ctx) {
    ctx.waitUntil(
      runOnce(env).then((result) => {
        console.log(`refresh-timer: started=${result.started} reason=${result.reason}`);
      }),
    );
  },
  async fetch() {
    return new Response("Not found", { status: 404 });
  },
};
