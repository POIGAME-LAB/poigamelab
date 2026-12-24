(() => {
  "use strict";

  // 攻略記事に、記事内で案件を紹介しているポイントサイトの新規登録用紹介リンク［PR］を出す。
  // 紹介URL・コードは site-referrals.js だけを参照する。
  const OFFER_LINKS = [
    { site: "warau", host: "www.warau.jp", path: "/contents/" },
    { site: "moppy", host: "pc.moppy.jp", path: "/ad/" },
    { site: "amefuri", host: "www.amefri.net", path: "/detail" },
    { site: "hapitas", host: "hapitas.jp", path: "/" },
    { site: "point_town", host: "www.pointtown.com", path: "/" },
    { site: "mikoshi", host: "web.mikoshi.jp", path: "/" }
  ];

  const siteOf = (link) => {
    let url;
    try { url = new URL(link.href); } catch (_) { return ""; }
    const hit = OFFER_LINKS.find((o) => url.hostname === o.host && url.pathname.startsWith(o.path));
    return hit ? hit.site : "";
  };

  const el = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  };

  const render = () => {
    const main = document.querySelector("main");
    const registry = window.POIGAME_REFERRALS;
    if (!main || !registry) return;

    const current = main.querySelector("[data-guide-referrals]");
    const offerLinks = [...main.querySelectorAll("a[href]")].filter((a) => !a.closest("[data-guide-referrals]") && siteOf(a));
    const referrals = [...new Set(offerLinks.map(siteOf))]
      .map((site) => registry.get(site))
      .filter(Boolean);
    const key = referrals.map((r) => r.site).join(",");
    if (!referrals.length || current?.getAttribute("data-guide-referrals") === key) return;
    current?.remove();

    const box = el("aside", "guide-referrals");
    box.setAttribute("data-guide-referrals", key);
    box.appendChild(el("h2", "", "［PR］まだ会員登録していない人へ"));
    box.appendChild(el("p", "", "下は新規会員登録用の紹介リンクです。先に登録してから、同じポイントサイトで案件の条件・対象OS・期限を確認してください。紹介特典には各サイトの条件があります。登録者が条件を満たすと、当サイトの運営者が紹介特典を受け取ることがあります。"));

    const list = el("ul", "");
    referrals.forEach((referral) => {
      const item = el("li", "");
      item.appendChild(el("strong", "", referral.name));
      if (referral.url) {
        const link = el("a", "referral-link", `${referral.name}に新規登録する［PR］`);
        link.href = referral.url;
        link.target = "_blank";
        link.rel = "sponsored noopener noreferrer";
        item.appendChild(link);
      }
      if (referral.code) item.appendChild(el("span", "", `紹介コード：${referral.code}`));
      list.appendChild(item);
    });
    box.appendChild(list);

    const style = el("style", "", ".guide-referrals{margin-top:22px;padding:22px;border:1px solid #ded2ff;border-radius:18px;background:#fff;overflow-wrap:anywhere}.guide-referrals h2{margin:0 0 8px;font-size:19px;line-height:1.5;color:#28125f}.guide-referrals p{margin:0;font-size:13px;color:#665c78}.guide-referrals ul{margin:12px 0 0;padding:0;list-style:none}.guide-referrals li{display:flex;flex-wrap:wrap;align-items:center;gap:6px 14px;margin-top:10px;font-size:13px}.guide-referrals a{display:inline-block;padding:9px 16px;border-radius:999px;background:#7047ff;color:#fff;font-weight:800;text-decoration:none}");
    if (!document.querySelector("[data-guide-referrals-style]")) {
      style.setAttribute("data-guide-referrals-style", "");
      document.head.appendChild(style);
    }

    // 最初の案件リンクがある章の直後（章の外なら本文の末尾）に置く。
    const section = offerLinks.find((a) => a.closest("main section:not(.hero)"))?.closest("main section:not(.hero)");
    if (section) section.after(box);
    else main.appendChild(box);
  };

  // 「現在の確認済み案件」はあとから読み込まれるため、本文の変化も見る。
  const start = () => {
    render();
    const main = document.querySelector("main");
    if (main) new MutationObserver(render).observe(main, { childList: true, subtree: true });
  };

  if (window.POIGAME_REFERRALS) return start();
  const script = document.createElement("script");
  script.src = "site-referrals.js";
  script.addEventListener("load", start);
  document.body.appendChild(script);
})();
