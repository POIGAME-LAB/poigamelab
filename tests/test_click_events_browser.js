// 紹介リンクと案件リンクのクリックが別々のイベントになることを、実際の site-footer.js で確かめる。
"use strict";
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const { chromium } = require("playwright");

const footer = fs.readFileSync(path.join(__dirname, "..", "site-footer.js"), "utf-8");
const html = `<!DOCTYPE html><body><main>
<a id="ref1" class="referral-button" href="https://pc.moppy.jp/entry/invite.php">登録</a>
<a id="ref2" class="referral-link" href="https://www.warau.jp/friend/reg/x">登録</a>
<a id="off1" class="offer-button" href="https://www.warau.jp/contents/point/1">案件</a>
<a id="off2" class="offer-link" href="https://pc.moppy.jp/ad/detail.php">案件</a>
<div id="current-verified-offers"><a id="off3" href="https://hapitas.jp/item/detail/1">案件</a></div>
<a id="off4" href="https://www.warau.jp/contents/point/2">攻略本文の案件</a>
<a id="out" href="https://example.com/">出典</a>
</main></body>`;

(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.route("**/*", (route) => route.request().url() === "https://poigamelab.com/x.html"
      ? route.fulfill({ contentType: "text/html; charset=utf-8", body: html })
      : route.abort());
    await page.goto("https://poigamelab.com/x.html");
    await page.evaluate(() => {
      window.sent = [];
      window.gtag = (type, name) => { if (type === "event") window.sent.push(name); };
      document.addEventListener("click", (e) => e.preventDefault());
    });
    await page.addScriptTag({ content: footer });
    await page.evaluate(() => { window.gtag = (type, name) => { if (type === "event") window.sent.push(name); }; });
    const expected = { ref1: "referral_click", ref2: "referral_click", off1: "offer_click", off2: "offer_click",
      off3: "offer_click", off4: "offer_click", out: "outbound_click" };
    for (const [id, name] of Object.entries(expected)) {
      const got = await page.evaluate((i) => { window.sent.length = 0; document.getElementById(i).click(); return [...window.sent]; }, id);
      assert.deepStrictEqual(got, [name], id);
    }
    console.log("click events: OK");
  } finally { await browser.close(); }
})().catch((error) => { console.error(error); process.exit(1); });
