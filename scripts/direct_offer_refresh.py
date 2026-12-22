#!/usr/bin/env python3
from __future__ import annotations

import csv
import html
import hashlib
import json
import re
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from html.parser import HTMLParser
from http.cookiejar import CookieJar
from urllib.parse import parse_qs, quote_plus, urljoin, urlparse
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, HTTPCookieProcessor, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "config" / "refresh_policy.json"
TARGETS = ROOT / "config" / "game_targets.json"
SOURCES = ROOT / "config" / "point_sources.json"
OFFERWALL_PROVIDERS = ROOT / "config" / "offerwall_providers.json"
PUBLISHED = ROOT / "data" / "published_offers.csv"
STATUS = ROOT / "data" / "comparison_refresh_status.json"
LEGACY_STATUS = ROOT / "data" / "refresh_status.json"
REVIEW = ROOT / "data" / "comparison_review_queue.json"
NEW_GAME_QUEUE = ROOT / "data" / "new_game_candidate_queue.json"
NEW_GAME_HISTORY = ROOT / "data" / "new_game_candidate_history.json"
EXISTING_GAME_QUEUE = ROOT / "data" / "existing_game_candidate_queue.json"

FIELDS = [
    "offerKey", "game", "site", "provider", "reward", "condition", "platform",
    "type", "deadline", "updatedAt", "url", "sourceUrl", "verified"
]

DETAIL_QUERY_KEYS = {"point_id", "site_id", "s_id", "itemid", "campaign_id", "campaignid", "cd_client", "id"}

def now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

def today_jst():
    return (datetime.now(timezone.utc) + timedelta(hours=9)).date().isoformat()


def device_only(source):
    return source.get("acquisition_lane") == "device"


def source_health(sources, fetch_cache, snapshots, decisions, candidates):
    """Independent dimensions: transport success is not publication success.

    Requests include shared listings/ranking; parse counts cover existing-game
    details only. Deduplicate repeated inspection of the same cached page.
    """
    health = []
    for sid, source in sources.items():
        requests = [value for (source_id, _), value in fetch_cache.items() if source_id == sid]
        parsed = {offer_identity_key(i.get("url"), sid) for i in snapshots
                  if i.get("source") == sid and (i.get("sourceEvidence") or {}).get("state") == "parsed"}
        eligible = {d.get("identity") for d in decisions
                    if d.get("source") == sid and d.get("publicationEligible") is True}
        pending = {offer_identity_key(i.get("firstPartyCandidateUrl"), sid) for i in candidates if i.get("source") == sid}
        pending |= parsed - eligible
        pending.discard("")
        pending.discard(None)
        pending -= eligible
        failed = sum(error is not None for _, error in requests)
        successful = len(requests) - failed
        health.append({
            "source": sid, "lane": "device" if device_only(source) else "cloud",
            "deviceOnly": device_only(source), "fetchSuccess": successful,
            "fetchFailed": failed, "parseSuccess": len(parsed),
            "parseScope": "existing_game_details", "publicationEligible": len(eligible),
            "candidateOnly": len(pending),
            "state": ("device_only" if device_only(source) else "publication_eligible" if eligible
                      else "candidate_only" if pending else "parsed" if parsed
                      else "fetch_failed" if failed and not successful
                      else "fetched" if successful else "not_attempted"),
        })
    return health

def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))

def source_host_allowed(url, source):
    try:
        parsed = urlparse(str(url or ""))
        port = parsed.port
    except (TypeError, ValueError):
        return False
    # Scheduled evidence collection is HTTPS-only. Reject credentials and
    # non-standard ports so a same-domain redirect cannot silently downgrade
    # transport security or reach an unexpected service.
    if (parsed.scheme != "https" or parsed.username is not None or parsed.password is not None
            or port not in {None, 443}):
        return False
    host = (parsed.hostname or "").lower()
    domains = [str(x).lower().strip() for x in (source.get("search_domains") or []) if str(x).strip()]
    # Every allowed host must be registered explicitly. Listing an apex domain
    # must not implicitly trust arbitrary sibling subdomains.
    return host in domains

class FirstPartyRedirectHandler(HTTPRedirectHandler):
    def __init__(self, source):
        super().__init__()
        self.source = source

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not source_host_allowed(newurl, self.source):
            raise ValueError("redirect left registered first-party domains")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_first_party(url, source, timeout=15, max_bytes=1200000, *, opener=None,
                      extra_headers=None):
    if not source_host_allowed(url, source):
        raise ValueError("URL is outside registered first-party domains")
    mobile = bool(source.get("mobile", True))
    ua = (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 "
        "Mobile/15E148 Safari/604.1"
        if mobile else
        "Mozilla/5.0 (compatible; POIGAMELAB/1.0; +https://poigamelab.com/)"
    )
    headers = {
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "ja,en-US;q=0.7,en;q=0.5",
    }
    for key, value in (extra_headers or {}).items():
        if key in {"Referer", "X-Requested-With", "Accept"} and isinstance(value, str):
            headers[key] = value
    req = Request(url, headers=headers)
    opener = opener or build_opener(FirstPartyRedirectHandler(source))
    with opener.open(req, timeout=timeout) as response:
        final_url = response.geturl() if hasattr(response, "geturl") else url
        if not source_host_allowed(final_url, source):
            raise ValueError("redirect left registered first-party domains")
        data = response.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError("response exceeds byte limit; incomplete evidence rejected")
        charset = None
        try:
            charset = response.headers.get_content_charset()
        except Exception:
            pass
    if not charset:
        # Some legacy Japanese first-party pages omit the HTTP charset while
        # declaring Shift_JIS in HTML. Sniff only the bounded response head.
        match = re.search(
            br"(?i)charset\s*=\s*['\"]?\s*([a-z0-9._-]+)",
            data[:16384],
        )
        if match:
            charset = match.group(1).decode("ascii", errors="ignore")
    try:
        decoded = data.decode(charset or "utf-8", errors="replace")
    except LookupError:
        decoded = data.decode("utf-8", errors="replace")
    return decoded, final_url


def source_participates_in_new_game_ranking(source):
    """Whether discovery health from this source can affect reward ranking."""
    return not device_only(source) and (
        source.get("scheduled_fetch_enabled", True) is True
        or (
            source.get("coverage_detail_review_enabled") is True
            and source.get("coverage_detail_review_mode") == "candidate_only"
        )
    )


def listing_session_required(url, source):
    bootstrap = str(source.get("listing_session_bootstrap_url") or "").strip()
    hints = [
        str(value).strip().lower()
        for value in (source.get("listing_session_url_hints") or [])
        if str(value).strip()
    ]
    if not bootstrap or not source_host_allowed(bootstrap, source) or not hints:
        return False
    try:
        parsed = urlparse(str(url or ""))
    except (TypeError, ValueError):
        return False
    combined = ((parsed.path or "") + "?" + (parsed.query or "")).lower()
    return any(hint in combined for hint in hints)


def summarize_fetch_error(error):
    """Keep diagnostic categories, never untrusted response/exception text.

    A status code describes this fetch, not the offer's availability. In
    particular, HTTPError subclasses URLError and must be checked first.
    """
    if isinstance(error, HTTPError):
        code = error.code
        return f"http_status_{code}" if type(code) is int and 100 <= code <= 599 else "http_error"
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, URLError):
        return "timeout" if isinstance(error.reason, TimeoutError) else "network_error"
    if isinstance(error, ConnectionError):
        return "network_error"
    if isinstance(error, ValueError):
        return {
            "URL is outside registered first-party domains": "first_party_url_rejected",
            "redirect left registered first-party domains": "first_party_redirect_rejected",
            "response exceeds byte limit; incomplete evidence rejected": "response_too_large",
        }.get(str(error), "fetch_error")
    return "fetch_error"


def visible_text(raw):
    x = re.sub(r"(?is)<(?:script|style|noscript|svg)\b[^>]*>.*?</(?:script|style|noscript|svg)>", " ", raw or "")
    x = re.sub(r"(?s)<[^>]+>", " ", x)
    return re.sub(r"\s+", " ", html.unescape(x)).strip()

def normalized_text(value):
    return re.sub(r"\s+", "", str(value or "")).casefold()

def target_present(text, aliases):
    hay = normalized_text(text)
    return any(normalized_text(a) in hay for a in aliases if str(a).strip())

def detail_like(url, source):
    try:
        p = urlparse(url)
    except Exception:
        return False
    combined = ((p.path or "") + "?" + (p.query or "")).lower()
    hints = [str(x).lower() for x in (source.get("direct_detail_url_hints") or []) if str(x)]
    if any(h in combined for h in hints):
        return True
    query_keys = {x.split("=", 1)[0].lower() for x in (p.query or "").split("&") if "=" in x}
    if query_keys & DETAIL_QUERY_KEYS:
        return True
    return any(h in (p.path or "").lower() for h in (
        "pointentrance", "/ad_details/", "/campaigns/details/", "/ad/detail", "/item/detail/"
    ))

def target_listing_urls(source, aliases):
    """Return bounded first-party listing URLs for one target game.

    A source may provide a reviewed search template containing exactly one
    {query} placeholder. Only the primary alias is used so scheduled checks stay
    bounded and predictable. Generated URLs must still pass the first-party
    HTTPS allowlist before any fetch occurs.
    """
    configured = [
        str(x).strip() for x in (source.get("direct_listing_urls") or [])
        if str(x).strip()
    ]
    template = source.get("direct_search_url_template")
    if template is None:
        return configured
    if (not isinstance(template, str) or template.count("{query}") != 1
            or "{" in template.replace("{query}", "")
            or "}" in template.replace("{query}", "")):
        return configured
    primary = next((str(x).strip() for x in aliases if str(x).strip()), "")
    if not primary:
        return configured
    candidate = template.replace("{query}", quote_plus(primary, safe=""))
    if source_host_allowed(candidate, source):
        return [candidate] + configured
    return configured


def discover_detail_links(raw, base_url, source, aliases, limit=8):
    """Discover first-party detail links without leaking target context across cards."""
    found = []
    seen = set()
    try:
        anchors = EvidenceHTML(raw or "").root.find(tag="a")
    except (TypeError, ValueError, RecursionError):
        return found

    for anchor in anchors:
        href = html.unescape(anchor.attrs.get("href", "")).strip()
        absolute = urljoin(base_url, href)
        if not source_host_allowed(absolute, source) or not detail_like(absolute, source):
            continue

        anchor_label = evidence_text(anchor).strip()
        generic_labels = {
            "詳細", "詳細を見る", "もっと見る", "案件を見る", "ポイントを貯める",
            "参加する", "今すぐ参加", "こちら", "more", "detail"
        }
        anchor_label_is_descriptive = (
            bool(anchor_label)
            and anchor_label.casefold() not in generic_labels
            and 2 <= len(anchor_label) <= 240
        )

        # Descriptive detail links already bind title and URL to one offer.
        # Do not widen them to a shared mobile grid where a sibling target can
        # make unrelated links look like matches. Only generic/blank links may
        # borrow text from their nearest bounded card container.
        matched = target_present(anchor_label, aliases)
        # Some sites (Amefuri: <div class="projectList__box"> with an empty overlay <a>) use card
        # classes the generic tokens below do not know. A source may list its reviewed card
        # classes in "listing_card_class_tokens"; without this, Amefuri never matched a single
        # catalog game (2026-11-24: 0 of 323 listed offers).
        extra_card_tokens = tuple(
            str(x).strip().casefold() for x in (source.get("listing_card_class_tokens") or [])
            if str(x).strip()
        )
        if not anchor_label_is_descriptive:
            node = anchor.parent
            depth = 0
            while not matched and node is not None and node.parent is not None and depth < 4:
                marker = " ".join([
                    node.tag,
                    node.attrs.get("id", ""),
                    node.attrs.get("class", ""),
                ]).casefold()
                is_card_boundary = (
                    node.tag in {"article", "li", "tr"}
                    or any(token in marker for token in (
                        "card", "offer", "campaign", "service-item", "result-item"
                    ))
                    or any(token in marker for token in extra_card_tokens)
                )
                if is_card_boundary:
                    context = evidence_text(node)
                    if len(context) <= 1400 and target_present(context, aliases):
                        matched = True
                    break
                node = node.parent
                depth += 1

        if not matched:
            continue
        key = absolute.split("#", 1)[0]
        if key in seen:
            continue
        seen.add(key)
        found.append(key)
        if len(found) >= limit:
            break
    return found

def discover_first_party_listing_candidates(raw, base_url, source, aliases, limit=8):
    """Return non-publishable first-party detail URL candidates from one listing.

    This only proves that a target-linked detail URL was present on an official
    listing page. Reward, platform, conditions, and publication eligibility
    remain unverified until the detail is independently reviewed.
    """
    if str(source.get("id") or "") == "nifty_point":
        try:
            return discover_nifty_target_listing_candidates(
                raw, base_url, source, aliases, limit=limit
            )
        except (ValueError, TypeError, RecursionError):
            return []
    if str(source.get("id") or "") == "gmo_point":
        try:
            return discover_gmo_point_target_listing_candidates(
                raw, base_url, source, aliases, limit=limit
            )
        except (ValueError, TypeError, RecursionError):
            return []
    if str(source.get("id") or "") == "mikoshi":
        try:
            return discover_mikoshi_target_listing_candidates(
                raw, base_url, source, aliases, limit=limit
            )
        except (ValueError, TypeError, RecursionError):
            return []
    if str(source.get("id") or "") == "trima":
        try:
            return discover_trima_target_listing_candidates(
                raw, base_url, source, aliases, limit=limit
            )
        except (ValueError, TypeError, RecursionError):
            return []
    detail_urls = discover_detail_links(raw, base_url, source, aliases, limit=limit)
    game_label = next((str(x).strip() for x in aliases if str(x).strip()), "")
    return [{
        "source": str(source.get("id") or ""),
        "sourceLabel": str(source.get("name") or source.get("id") or ""),
        "providerHint": "",
        "gameLabel": game_label,
        "platformHint": "",
        "rewardYenHint": "",
        "firstPartyCandidateUrl": url,
    } for url in detail_urls]

def normalized_game_title_key(value):
    """Conservative key for matching known game titles and aliases.

    This removes presentation punctuation/spacing and common platform suffixes
    but intentionally keeps substantive words and numbers.
    """
    text = html.unescape(str(value or "")).strip().casefold()
    text = re.sub(r"^(?:ios|android|and)[ _：:・\-]+", "", text, flags=re.I)
    text = re.sub(r"[（(](?:ios|android)[）)]$", "", text, flags=re.I)
    text = text.replace("＆", "&")
    text = re.sub(r"[\s・･·／/｜|：:‐‑‒–—―_\-]+", "", text)
    text = re.sub(r"[【】\[\]（）()「」『』〈〉《》]", "", text)
    return text[:220]


def known_game_title_keys(targets):
    keys = set()
    for target in targets or []:
        values = [target.get("game")] + list(target.get("aliases") or [])
        for value in values:
            key = normalized_game_title_key(value)
            if key:
                keys.add(key)
    return keys


def context_matches_known_game(context, targets):
    """Match known games using reviewed aliases plus conservative title keys."""
    text = str(context or "")
    aliases = []
    for target in targets or []:
        game = str(target.get("game") or "").strip()
        if game:
            aliases.append(game)
        aliases.extend(str(x).strip() for x in (target.get("aliases") or []) if str(x).strip())

    if target_present(text, aliases):
        return True

    context_key = normalized_game_title_key(text)
    if not context_key:
        return False
    for key in known_game_title_keys(targets):
        if len(key) >= 4 and key in context_key:
            return True
    return False


def new_game_title_cluster_key(value):
    """Conservative review-only title key for clustering new-game candidates.

    Only explicit OS decorations and whitespace are normalized. The key is not
    an identity and never authorizes game creation or publication.
    """
    text = html.unescape(str(value or "")).strip()
    text = re.sub(r"^(?:iOS|Android|And)[ _：:・-]+", "", text, flags=re.I)
    text = re.sub(r"[（(](?:iOS|Android)[）)]$", "", text, flags=re.I)
    text = re.sub(r"\s+", "", text).casefold()
    return text[:180]


def classify_new_game_candidate(item):
    """Assign a conservative review score for whether a new candidate is a game.

    This classifier never deletes candidates and never authorizes publication.
    It prioritizes review from explicit title signals plus tightly-scoped
    gameplay progress language exposed by first-party listing conditions.
    """
    title = str((item or {}).get("titleHint") or "").strip()
    description = str((item or {}).get("descriptionHint") or "").strip()
    normalized = normalized_text(title)
    score = 0
    reasons = []

    positive_markers = (
        "ゲーム", "rpg", "パズル", "シミュレーション", "ストラテジー",
        "放置", "育成", "バトル", "サバイバル", "冒険", "クエスト",
        "アプリゲーム", "game"
    )
    negative_markers = (
        "クレジットカード", "カード発行", "証券", "fx", "銀行口座",
        "口座開設", "保険", "ローン", "不動産", "電気",
        "宅配", "サブスク", "会員登録", "無料登録", "資料請求",
        "アンケート", "モニター", "ショッピング"
    )

    for marker in positive_markers:
        if normalized_text(marker) in normalized:
            score += 2
            reasons.append("positive:" + marker)
    for marker in negative_markers:
        if normalized_text(marker) in normalized:
            score -= 3
            reasons.append("negative:" + marker)
    if re.search(r"(?:都市|プロパン|lp)ガス|ガス(?:会社|料金|契約|切替|申込)", title, re.I):
        score -= 3
        reasons.append("negative:gas_service")

    if re.search(r"(?:lv|level|レベル)\s*\d+", title, re.I):
        score += 2
        reasons.append("positive:level")
    if re.search(r"(?:城|本部|司令部|ランク|ステージ)\s*\d+", title):
        score += 1
        reasons.append("positive:progress_condition")
    # App-offer titles often omit genre words entirely. Explicit in-game
    # progression/completion language is a stronger game signal than the name.
    progress_patterns = (
        r"ステージ\s*\d", r"\d+\s*ステージ", r"チャプター\s*\d",
        r"フロア\s*\d", r"ワールド\s*\d", r"(?:レベル|lv)\s*\d",
        r"(?:ステージ|チャプター|フロア|ワールド|boss|ボス).*?クリア",
        r"(?:勝利(?:数)?|プレイヤーレベル|勢力)\s*\d",
        r"(?:ステージ|チャプター|フロア|ワールド|アクティビティ|challenge)\s*\d",
        r"(?:ソリティア|solitaire|idle|fighter|kingdom|mafia|zombie|ゾンビ|勇者|魔王|商人|三國|三国|戦国|rpg|merge|マージ|waterpark|ハイローラー)",
    )
    if any(re.search(pattern, title, re.I) for pattern in progress_patterns):
        score += 2
        reasons.append("positive:explicit_game_progress")

    # App catalogs such as Trima often keep the game name clean and put the
    # actual progression target in a separate rule field. Count only strongly
    # game-shaped progress conditions here. Generic "mission complete" text is
    # intentionally excluded because non-game apps also use that wording.
    condition_progress_patterns = (
        r"(?:プレイヤー|プレーヤー)?レベル\s*\d+\s*(?:到達|クリア|突破)",
        r"(?:ステージ|チャプター|フロア|ワールド|難易度)\s*\d+\s*(?:到達|クリア|突破)",
        r"マップ\s*\d+\s*(?:到達|クリア|アンロック)",
        r"(?:城|本部|司令部)\s*(?:レベル|lv)?\s*\d+\s*(?:到達|突破|建設|クリア)?",
        r"\d+\s*(?:レベル|ステージ)\s*(?:到達|クリア|突破)",
    )
    if any(re.search(pattern, description, re.I) for pattern in condition_progress_patterns):
        score += 2
        reasons.append("positive:condition_game_progress")

    if re.search(r"(?:step\s*up|stepup|各成果地点到達|各ミッションクリア|ミッション全クリア)", title, re.I):
        score += 2
        reasons.append("positive:achievement_app")

    if score >= 2:
        bucket = "likely_game"
    elif score <= -2:
        bucket = "likely_non_game"
    else:
        bucket = "review"

    return {
        "classification": bucket,
        "scope": "achievement_app" if bucket == "likely_game" else "review",
        "classificationScore": score,
        "classificationReasons": reasons[:12],
        "classificationReviewOnly": True,
        "classificationAuthorized": False,
    }


def load_new_game_history(path):
    if not path.exists():
        return {"version": 1, "items": {}}
    try:
        value = load_json(path)
    except (OSError, ValueError, TypeError):
        return {"version": 1, "items": {}}
    if not isinstance(value, dict) or not isinstance(value.get("items"), dict):
        return {"version": 1, "items": {}}
    return value


def new_game_history_key(item):
    source = str((item or {}).get("source") or "").strip()
    identity = str((item or {}).get("offerIdentity") or "").strip()
    if source and identity:
        return source + "|" + identity
    url = str((item or {}).get("firstPartyCandidateUrl") or "").strip()
    return source + "|" + exact_url_key(url)


def build_new_game_history(current_items, previous, checked_at):
    """Track first/last seen without changing publication state."""
    previous_items = (previous or {}).get("items") if isinstance(previous, dict) else {}
    if not isinstance(previous_items, dict):
        previous_items = {}

    current_keys = set()
    out = {}
    for item in current_items or []:
        key = new_game_history_key(item)
        if not key:
            continue
        current_keys.add(key)
        prior = previous_items.get(key) if isinstance(previous_items.get(key), dict) else {}
        first_seen = str(prior.get("firstSeen") or checked_at)
        seen_count = int(prior.get("seenCount") or 0) + 1
        out[key] = {
            "source": str(item.get("source") or ""),
            "offerIdentity": str(item.get("offerIdentity") or ""),
            "titleHint": str(item.get("titleHint") or ""),
            "firstPartyCandidateUrl": str(item.get("firstPartyCandidateUrl") or ""),
            "firstSeen": first_seen,
            "lastSeen": checked_at,
            "seenCount": seen_count,
            "active": True,
            "isNewToday": first_seen == checked_at,
            "candidateOnly": True,
            "autoCreateAuthorized": False,
            "publicationAuthorized": False,
        }

    for key, prior in previous_items.items():
        if key in current_keys or not isinstance(prior, dict):
            continue
        stale = dict(prior)
        stale["active"] = False
        stale["isNewToday"] = False
        stale["lastMissingAt"] = checked_at
        stale["candidateOnly"] = True
        stale["autoCreateAuthorized"] = False
        stale["publicationAuthorized"] = False
        out[key] = stale

    return {
        "version": 1,
        "checkedAt": checked_at,
        "items": out,
    }


def build_new_game_review_priority(items, clusters):
    """Create review-only priorities from classification and source corroboration."""
    source_counts = {}
    candidate_counts = {}
    for cluster in clusters or []:
        key = str(cluster.get("clusterKey") or "")
        source_counts[key] = int(cluster.get("sourceCount") or 0)
        candidate_counts[key] = int(cluster.get("candidateCount") or 0)

    ranked = []
    for item in items or []:
        key = new_game_title_cluster_key(item.get("titleHint"))
        classification = str(item.get("classification") or "review")
        base = {"likely_game": 30, "review": 10, "likely_non_game": -20}.get(classification, 0)
        corroboration = min(source_counts.get(key, 0), 5) * 15
        duplicates = min(max(candidate_counts.get(key, 0) - 1, 0), 5) * 2
        total = base + corroboration + duplicates

        if total >= 55:
            band = "high"
        elif total >= 25:
            band = "medium"
        else:
            band = "low"

        ranked.append({
            "clusterKey": key,
            "titleHint": str(item.get("titleHint") or ""),
            "source": str(item.get("source") or ""),
            "classification": classification,
            "sourceCount": source_counts.get(key, 0),
            "reviewPriorityScore": total,
            "reviewPriority": band,
            "reviewOnly": True,
            "autoCreateAuthorized": False,
            "publicationAuthorized": False,
        })

    ranked.sort(
        key=lambda x: (-x["reviewPriorityScore"], -x["sourceCount"], x["titleHint"])
    )
    return ranked


def build_new_game_candidate_clusters(items):
    """Build review-only multi-source clusters without changing raw candidates."""
    buckets = {}
    for item in items or []:
        key = new_game_title_cluster_key(item.get("titleHint"))
        if not key:
            continue
        buckets.setdefault(key, []).append(item)

    clusters = []
    for key, members in buckets.items():
        sources = sorted({
            str(item.get("source") or "").strip()
            for item in members if str(item.get("source") or "").strip()
        })
        title_hints = []
        for item in members:
            title = str(item.get("titleHint") or "").strip()
            if title and title not in title_hints:
                title_hints.append(title)
        clusters.append({
            "clusterKey": key,
            "sourceCount": len(sources),
            "candidateCount": len(members),
            "sources": sources,
            "titleHints": title_hints[:12],
            "reviewOnly": True,
            "identityAuthorized": False,
            "autoCreateAuthorized": False,
            "publicationAuthorized": False,
        })

    return sorted(
        clusters,
        key=lambda item: (-item["sourceCount"], -item["candidateCount"], item["clusterKey"])
    )


def listing_anchor_in_scope(anchor, source):
    """Limit listing discovery to a reviewed first-party container when configured.

    Most sources expose only offer cards in their listing body. Powl also embeds
    sidebar rankings and trend links that point at /reward/<id>; treating those
    as part of the primary app listing inflates the discovery universe. A
    source-specific container class keeps the generic discovery code reusable
    while failing closed when the reviewed container is absent.
    """
    required_class = str(source.get("new_game_discovery_container_class") or "").strip()
    if not required_class:
        return True
    node = anchor.parent
    for _ in range(8):
        if node is None:
            break
        if required_class in node.attrs.get("class", "").split():
            return True
        node = node.parent
    return False


def listing_detail_identity_signature(raw, base_url, source, limit=5000):
    """Return a stable signature of first-party detail identities on one listing page."""
    source_id = str(source.get("id") or "")
    if source_id == "mikoshi":
        return mikoshi_listing_detail_identity_signature(
            raw, base_url, source, limit=limit
        )
    if source_id == "trima":
        return trima_listing_detail_identity_signature(
            raw, base_url, source, limit=limit
        )
    if source_id == "nifty_point":
        return nifty_listing_detail_identity_signature(
            raw, base_url, source, limit=limit
        )
    if source_id == "gmo_point":
        return gmo_point_listing_detail_identity_signature(
            raw, base_url, source, limit=limit
        )
    identities = []
    seen = set()
    try:
        anchors = EvidenceHTML(raw or "").root.find(tag="a")
    except (TypeError, ValueError, RecursionError):
        return tuple()
    for anchor in anchors:
        href = html.unescape(anchor.attrs.get("href", "")).strip()
        absolute = urljoin(base_url, href).split("#", 1)[0]
        if not source_host_allowed(absolute, source) or not detail_like(absolute, source):
            continue
        if not listing_anchor_in_scope(anchor, source):
            continue
        identity = offer_identity_key(absolute, str(source.get("id") or ""))
        if not identity or identity in seen:
            continue
        seen.add(identity)
        identities.append(identity)
        if len(identities) >= max(1, min(int(limit or 5000), 5000)):
            break
    return tuple(sorted(identities))


def paginated_listing_url(source, page, template=None):
    """Build one reviewed page/offset listing URL without accepting extra templates.

    ``template`` selects one reviewed template (the primary one or an entry of
    ``new_game_discovery_extra_page_url_templates``); it defaults to the primary.
    """
    if template is None:
        template = source.get("new_game_discovery_page_url_template")
    if not isinstance(template, str):
        return ""
    page_tokens = template.count("{page}")
    start_tokens = template.count("{start}")
    if page_tokens + start_tokens != 1:
        return ""
    remainder = template.replace("{page}", "").replace("{start}", "")
    if "{" in remainder or "}" in remainder:
        return ""
    page_number = int(page)
    if page_number < 1:
        return ""
    if str(source.get("id") or "") == "gmo_point" and page_tokens == 1:
        if page_number == 1:
            candidate = "https://colleee.net/programs/list?keywords=%E3%82%B2%E3%83%BC%E3%83%A0"
        else:
            candidate = template.replace("{page}", str(page_number))
    elif page_tokens == 1:
        candidate = template.replace("{page}", str(page_number))
    else:
        page_size = source.get("new_game_discovery_page_size")
        if type(page_size) is not int or not 1 <= page_size <= 200:
            return ""
        candidate = template.replace("{start}", str((page_number - 1) * page_size))
    return candidate if source_host_allowed(candidate, source) else ""


def discover_new_game_listing_candidates(raw, base_url, source, targets, limit=500):
    """Discover first-party detail links that do not map to a known game.

    This is discovery-only. A result never creates a game, publishes an offer,
    or trusts reward/condition text. Known games are suppressed by either a
    reviewed alias in bounded listing context or a known first-party offer
    identity.
    """
    source_id = str(source.get("id") or "")
    if source_id == "mikoshi":
        try:
            return discover_mikoshi_listing_candidates(
                raw, base_url, source, targets, limit=limit
            )
        except (ValueError, TypeError, RecursionError):
            return []
    if source_id == "trima":
        try:
            return discover_trima_listing_candidates(
                raw, base_url, source, targets, limit=limit
            )
        except (ValueError, TypeError, RecursionError):
            return []
    if source_id == "nifty_point":
        try:
            return discover_nifty_listing_candidates(
                raw, base_url, source, targets, limit=limit
            )
        except (ValueError, TypeError, RecursionError):
            return []
    if source_id == "gmo_point":
        try:
            return discover_gmo_point_listing_candidates(
                raw, base_url, source, targets, limit=limit
            )
        except (ValueError, TypeError, RecursionError):
            return []
    known_identities = set()
    for target in targets or []:
        known_urls = (target.get("known_urls_by_source") or {}).get(str(source.get("id") or ""), [])
        for known_url in known_urls or []:
            identity = offer_identity_key(known_url, str(source.get("id") or ""))
            if identity:
                known_identities.add(identity)

    known_aliases = []
    for target in targets or []:
        game = str(target.get("game") or "").strip()
        if game:
            known_aliases.append(game)
        known_aliases.extend(
            str(x).strip() for x in (target.get("aliases") or []) if str(x).strip()
        )

    found = []
    seen = set()
    try:
        anchors = EvidenceHTML(raw or "").root.find(tag="a")
    except (TypeError, ValueError, RecursionError):
        return found

    generic_labels = {
        "詳細", "詳細を見る", "もっと見る", "案件を見る", "ポイントを貯める",
        "参加する", "今すぐ参加", "こちら", "more", "detail"
    }

    for anchor in anchors:
        href = html.unescape(anchor.attrs.get("href", "")).strip()
        absolute = urljoin(base_url, href).split("#", 1)[0]
        if not source_host_allowed(absolute, source) or not detail_like(absolute, source):
            continue
        if not listing_anchor_in_scope(anchor, source):
            continue

        identity = offer_identity_key(absolute, str(source.get("id") or ""))
        if not identity or identity in known_identities or identity in seen:
            continue

        raw_anchor_label = evidence_text(anchor).strip()
        anchor_label = raw_anchor_label
        if str(source.get("id") or "") == "kurashiru_reward":
            h3_values = [
                evidence_text(node).strip()
                for node in anchor.find(tag="h3")
                if evidence_text(node).strip()
            ]
            if len(h3_values) == 1:
                anchor_label = h3_values[0]
        anchor_label_is_descriptive = (
            bool(anchor_label)
            and anchor_label.casefold() not in generic_labels
            and 2 <= len(anchor_label) <= 240
        )

        context = anchor_label
        node = anchor.parent
        depth = 0
        while node is not None and node.parent is not None and depth < 4:
            marker = " ".join([
                node.tag,
                node.attrs.get("id", ""),
                node.attrs.get("class", ""),
            ]).casefold()
            bounded = (
                node.tag in {"article", "li", "tr"}
                or any(token in marker for token in (
                    "card", "offer", "campaign", "service-item", "result-item", "item"
                ))
            )
            candidate_context = evidence_text(node)
            if candidate_context and len(candidate_context) <= 1400:
                context = candidate_context
            if bounded:
                break
            node = node.parent
            depth += 1

        # A descriptive first-party detail link is the narrowest offer identity.
        # Do not let a loose mobile grid ancestor containing a different known
        # game suppress every sibling offer. Generic links such as "詳細" still
        # require bounded surrounding context for known-game suppression.
        known_game_context = anchor_label if anchor_label_is_descriptive else context
        if context_matches_known_game(known_game_context, targets):
            continue

        title_hint = anchor_label
        if (not title_hint or title_hint.casefold() in generic_labels
                or len(title_hint) < 2 or len(title_hint) > 160):
            title_hint = context[:160].strip()
        if not title_hint:
            title_hint = "(title review required)"

        seen.add(identity)
        found.append({
            "source": str(source.get("id") or ""),
            "sourceLabel": str(source.get("name") or source.get("id") or ""),
            "titleHint": title_hint,
            "listingRewardText": (
                raw_anchor_label[:600]
                if str(source.get("id") or "") == "kurashiru_reward"
                else ""
            ),
            "firstPartyCandidateUrl": absolute,
            "offerIdentity": identity,
            "discoveryEvidence": "first_party_listing",
            "discoveryScope": str(source.get("new_game_discovery_scope")
                                  or source.get("coverage_scope") or "unspecified"),
            "fullCatalogObserved": source.get("full_catalog_discovery_enabled") is True,
            "candidateOnly": True,
            "firstPartyVerificationRequired": True,
            "autoCreateAuthorized": False,
            "publicationAuthorized": False,
        })
        if len(found) >= max(1, min(int(limit or 500), 2000)):
            break
    return found


def discover_offerwall_presence(raw, base_url, aliases, known_domains, limit=6):
    """Detect same-card offerwall links without following or storing them.

    Only normalized provider hostnames are returned. A target alias must appear
    in the anchor label or a bounded ancestor container; page-wide proximity is
    intentionally insufficient.
    """
    allowed = {str(x).lower().strip() for x in (known_domains or []) if str(x).strip()}
    found = []
    seen = set()
    try:
        anchors = EvidenceHTML(raw or "").root.find(tag="a")
    except (TypeError, ValueError, RecursionError):
        return found

    for anchor in anchors:
        href = html.unescape(anchor.attrs.get("href", "")).strip()
        try:
            p = urlparse(urljoin(base_url, href))
            port = p.port
        except (TypeError, ValueError):
            continue
        host = (p.hostname or "").lower()
        if (p.scheme != "https" or p.username is not None or p.password is not None
                or port not in {None, 443} or host not in allowed):
            continue

        matched = target_present(evidence_text(anchor), aliases)
        node = anchor.parent
        depth = 0
        while not matched and node is not None and node.parent is not None and depth < 4:
            context = evidence_text(node)
            # A large container is effectively page-wide and is not acceptable
            # evidence that the target belongs to this specific offerwall link.
            if len(context) > 1400:
                break
            if target_present(context, aliases):
                matched = True
                break

            marker = " ".join([
                node.tag,
                node.attrs.get("id", ""),
                node.attrs.get("class", ""),
            ]).casefold()
            is_card_boundary = (
                node.tag in {"article", "li", "tr"}
                or any(token in marker for token in ("card", "offer", "campaign", "service-item"))
            )
            if is_card_boundary:
                break
            node = node.parent
            depth += 1
        if not matched:
            continue

        if host in seen:
            continue
        seen.add(host)
        found.append(host)
        if len(found) >= limit:
            break
    return found

def coverage_query_url(discovery_source, aliases):
    """Build one bounded external comparison query URL for candidate discovery only."""
    template = discovery_source.get("query_url_template")
    if (not isinstance(template, str) or template.count("{query}") != 1
            or "{" in template.replace("{query}", "")
            or "}" in template.replace("{query}", "")):
        return ""
    primary = next((str(x).strip() for x in aliases if str(x).strip()), "")
    if not primary:
        return ""
    candidate = template.replace("{query}", quote_plus(primary, safe=""))
    return candidate if source_host_allowed(candidate, discovery_source) else ""


def _coverage_yen_hint(raw):
    value = str(raw or "").replace(",", "").strip()
    if not re.fullmatch(r"\d+(?:\.\d+)?", value):
        return None
    number = float(value)
    return int(number) if number.is_integer() else round(number, 2)


def discover_dokotoku_candidates(raw, aliases, discovery_source, limit=24):
    """Extract review-only hints from Dokotoku's reward/source/os/title rows."""
    text = visible_text(raw)
    if not target_present(text, aliases):
        return []

    mappings = discovery_source.get("candidate_source_aliases") or []
    candidates = []
    occurrence = 0
    for mapping in mappings:
        source_id = str(mapping.get("source") or "").strip()
        provider_hint = str(mapping.get("providerHint") or "").strip()
        labels = sorted(
            {str(x).strip() for x in (mapping.get("labels") or []) if str(x).strip()},
            key=len,
            reverse=True,
        )
        if not source_id or not labels:
            continue

        occupied = []
        for label in labels:
            start = 0
            while True:
                pos = text.find(label, start)
                if pos < 0:
                    break
                start = pos + len(label)
                if any(a <= pos < b for a, b in occupied):
                    continue
                occupied.append((pos, pos + len(label)))

                left = text[max(0, pos - 90):pos]
                reward_matches = list(re.finditer(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*円", left))
                if not reward_matches:
                    continue
                reward_yen = _coverage_yen_hint(reward_matches[-1].group(1))
                if reward_yen is None:
                    continue

                right = text[pos + len(label):pos + len(label) + 180]
                alias_hits = []
                for alias in aliases:
                    alias_value = str(alias or "").strip()
                    if not alias_value:
                        continue
                    alias_pos = right.find(alias_value)
                    if alias_pos >= 0:
                        alias_hits.append((alias_pos, alias_value))
                if not alias_hits:
                    continue
                alias_pos, alias_value = min(alias_hits, key=lambda item: item[0])
                if alias_pos > 90:
                    continue

                between = right[:alias_pos]
                platform = ""
                if re.search(r"(?:^|\s)a(?:\s|$)", between, flags=re.I):
                    platform = "Android"
                elif re.search(r"(?:^|\s)i(?:\s|$)", between, flags=re.I):
                    platform = "iOS"
                elif re.search(r"(?:^|\s)s(?:\s|$)", between, flags=re.I):
                    platform = ""

                occurrence += 1
                candidates.append({
                    "source": source_id,
                    "sourceLabel": label,
                    "providerHint": provider_hint,
                    "gameLabel": alias_value,
                    "platformHint": platform,
                    "rewardYenHint": reward_yen,
                    "occurrence": occurrence,
                })
                if len(candidates) >= max(1, min(int(limit or 24), 60)):
                    return candidates
    return candidates


def discover_coverage_candidates(raw, aliases, discovery_source, limit=24):
    """Extract review-only source/platform/reward hints from a comparison page.

    Third-party comparison data is never publication evidence. The parser uses
    short windows around configured source labels so unrelated page-wide values
    cannot silently become candidates.
    """
    if discovery_source.get("parser") == "dokotoku-row-v1":
        return discover_dokotoku_candidates(raw, aliases, discovery_source, limit=limit)

    text = visible_text(raw)
    if not target_present(text, aliases):
        return []

    mappings = discovery_source.get("candidate_source_aliases") or []
    candidates = []
    occurrence = 0
    for mapping in mappings:
        source_id = str(mapping.get("source") or "").strip()
        provider_hint = str(mapping.get("providerHint") or "").strip()
        labels = [str(x).strip() for x in (mapping.get("labels") or []) if str(x).strip()]
        if not source_id or not labels:
            continue
        # Longest labels first prevents "ハピタス" from shadowing
        # "ハピタス（AppDriver）" at the same location.
        labels = sorted(set(labels), key=len, reverse=True)
        occupied = []
        for label in labels:
            start = 0
            while True:
                pos = text.find(label, start)
                if pos < 0:
                    break
                start = pos + len(label)
                if any(a <= pos < b for a, b in occupied):
                    continue
                occupied.append((pos, pos + len(label)))

                left = text[max(0, pos - 260):pos]
                # The candidate title and reward must be close to the source
                # label. A page-wide target mention is intentionally insufficient.
                alias_positions = []
                for alias in aliases:
                    alias_norm = str(alias or "").strip()
                    if not alias_norm:
                        continue
                    p = left.rfind(alias_norm)
                    if p >= 0:
                        alias_positions.append((p, alias_norm))
                if not alias_positions:
                    continue
                alias_pos, alias_value = max(alias_positions, key=lambda item: item[0])
                segment = left[alias_pos:] + " " + label
                if len(segment) > 300:
                    continue
                reward_matches = list(re.finditer(r"([0-9][0-9,]*)\s*円", segment))
                if not reward_matches:
                    continue
                reward_yen = _to_int(reward_matches[-1].group(1))
                if reward_yen is None:
                    continue

                platform = platform_hint(segment)
                occurrence += 1
                candidates.append({
                    "source": source_id,
                    "sourceLabel": label,
                    "providerHint": provider_hint,
                    "gameLabel": alias_value,
                    "platformHint": platform,
                    "rewardYenHint": reward_yen,
                    "occurrence": occurrence,
                })
                if len(candidates) >= max(1, min(int(limit or 24), 60)):
                    return candidates
    return candidates


def coverage_candidate_is_covered(candidate, rows, game):
    """Return True only when a current public row already covers the hint.

    Reward/platform hints from comparison pages are not trusted as facts; they
    are used only to decide whether first-party verification work is missing.
    First-party listing candidates are matched by exact offer identity so two
    distinct detail URLs cannot collapse into one generic source-level match.
    """
    source_id = str(candidate.get("source") or "")
    reward = str(candidate.get("rewardYenHint") or "")
    platform = str(candidate.get("platformHint") or "")
    candidate_url = str(candidate.get("firstPartyCandidateUrl") or "")
    candidate_identity = offer_identity_key(candidate_url, source_id) if candidate_url else ""
    for row in rows:
        if str(row.get("game") or "") != game or str(row.get("site") or "") != source_id:
            continue
        if candidate_identity:
            row_identity = offer_identity_key(str(row.get("url") or ""), source_id)
            if not row_identity or row_identity != candidate_identity:
                continue
        if reward and str(row.get("reward") or "") != reward:
            continue
        stored_platform = str(row.get("platform") or "")
        if platform and platform != "iOS|Android" and stored_platform != platform:
            continue
        return True
    return False


def coverage_candidate_key(game, candidate, discovery_source_id=""):
    """Stable key for deduplicating review-only coverage gaps."""
    return (
        str(game or ""),
        str(candidate.get("source") or ""),
        str(candidate.get("providerHint") or ""),
        str(candidate.get("platformHint") or ""),
        str(candidate.get("rewardYenHint") or ""),
        str(candidate.get("firstPartyCandidateUrl") or ""),
        str(discovery_source_id or ""),
    )


def coverage_candidate_queue_item(game, candidate, discovery_source_id, discovery_url, checked_at, sources):
    """Build one non-publishable coverage-gap queue item.

    Third-party comparison data or a first-party listing presence is discovery
    evidence only. The explicit safety flags below are intentionally redundant
    so downstream tooling cannot treat this file as publication evidence.
    """
    candidate_source = str(candidate.get("source") or "")
    first_party_candidate_url = str(candidate.get("firstPartyCandidateUrl") or "")
    return {
        "game": str(game or ""),
        "source": candidate_source,
        "sourceLabel": candidate.get("sourceLabel"),
        "providerHint": candidate.get("providerHint"),
        "platformHint": candidate.get("platformHint"),
        "rewardYenHint": candidate.get("rewardYenHint"),
        "firstPartyCandidateUrl": first_party_candidate_url,
        "discoverySource": str(discovery_source_id or ""),
        "discoveryUrl": str(discovery_url or ""),
        "registeredSource": candidate_source in sources,
        "verificationState": (
            "first_party_detail_required" if first_party_candidate_url else "first_party_required"
        ),
        "firstPartyVerificationRequired": True,
        "publicationAuthorized": False,
        "candidateOnly": True,
        "checkedAt": checked_at,
    }


def _to_int(raw):
    digits = re.sub(r"[^\d]", "", str(raw or ""))
    if not digits:
        return None
    value = int(digits)
    if value <= 0 or value >= 1000000:
        return None
    return value

def reward_candidates(text):
    t = str(text or "")
    strong = []
    weak = []
    generic = []
    strong_patterns = [
        r"(?:累計|合計|総額|合計獲得)\s*[：:]?\s*(?:約)?\s*([0-9][0-9,]*)\s*(?:pt|ポイント|P|円)",
    ]
    weak_patterns = [
        r"(?:最大獲得|最大|最高還元)\s*[：:]?\s*(?:約)?\s*([0-9][0-9,]*)\s*(?:pt|ポイント|P|円)",
        r"(?:獲得ポイント|獲得pt|獲得P)\s*[：:]?\s*([0-9][0-9,]*)\s*(?:pt|ポイント|P|円)?",
    ]
    for pat in strong_patterns:
        for m in re.finditer(pat, t, re.I):
            v = _to_int(m.group(1))
            if v is not None:
                strong.append(v)
    for pat in weak_patterns:
        for m in re.finditer(pat, t, re.I):
            v = _to_int(m.group(1))
            if v is not None:
                weak.append(v)
    for m in re.finditer(r"(?<![\d,])([0-9][0-9,]*)\s*(?:pt|ポイント|P|円)(?![ぁ-んァ-ヶ一-龠])", t, re.I):
        v = _to_int(m.group(1))
        if v is not None:
            generic.append(v)
    return sorted(set(strong)), sorted(set(weak)), sorted(set(generic))

def choose_existing_reward(text, old_reward):
    strong, weak, generic = reward_candidates(text)
    if len(strong) == 1:
        candidate = strong[0]
        method = "explicit_total_marker"
    elif len(strong) > 1:
        return None, "ambiguous_total_markers", strong, weak, generic
    elif len(weak) == 1:
        candidate = weak[0]
        method = "single_reward_marker"
    else:
        return None, "no_unambiguous_reward_marker", strong, weak, generic

    if old_reward > 0:
        ratio = candidate / old_reward
        if ratio < 0.40 or ratio > 2.50:
            return None, "reward_change_outside_safety_band", strong, weak, generic
    return candidate, method, strong, weak, generic

def platform_hint(text):
    low = str(text or "").casefold()
    ios = "ios" in low or "iphone" in low
    android = "android" in low
    if ios and not android:
        return "iOS"
    if android and not ios:
        return "Android"
    if ios and android:
        return "iOS|Android"
    return ""

def read_published():
    if not PUBLISHED.exists():
        return []
    with PUBLISHED.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))

def write_published(rows):
    tmp = PUBLISHED.with_suffix(PUBLISHED.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    tmp.replace(PUBLISHED)

def exact_url_key(url):
    try:
        p = urlparse(str(url or ""))
    except Exception:
        return ""
    if p.scheme not in {"http", "https"}:
        return ""
    return p._replace(fragment="").geturl()

def offer_identity_key(url, source_id):
    """Stable first-party offer identity across harmless URL variants.

    Point sites commonly move the same offer between www/ssl hosts or add
    navigation query parameters. Prefer the site's stable numeric offer ID
    when present, then fall back to well-known numeric detail paths.
    """
    exact = exact_url_key(url)
    if not exact:
        return ""
    try:
        p = urlparse(exact)
        query = parse_qs(p.query, keep_blank_values=False)
    except Exception:
        return f"{source_id}:url:{exact}"

    for key in ("point_id", "site_id", "s_id", "itemid", "campaign_id", "campaignid", "cd_client", "id"):
        values = query.get(key) or []
        if values:
            value = str(values[0]).strip()
            if value:
                # Moppy serves one offer as ?site_id=N (canonical) and ?s_id=N&track_ref=category
                # (app catalog). Both must be one identity, or the same offer is published twice
                # (2026-11-24: King Shot iOS appeared as two rows).
                label = "site_id" if str(source_id or "") == "moppy" and key == "s_id" else key
                return f"{source_id}:{label}:{value}"

    path = p.path or ""
    if str(source_id or "") == "trima":
        match = re.fullmatch(
            r"/ad/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
            r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12})/?",
            path,
        )
        if match:
            return f"trima:pathuuid:{match.group(1).lower()}"
    if str(source_id or "") == "nifty_point":
        match = re.fullmatch(r"/service/detail/([0-9A-Za-z]{12})/?", path)
        if match:
            return f"nifty_point:pathid:{match.group(1).upper()}"
    if str(source_id or "") == "gmo_point":
        match = re.fullmatch(r"/programs/([0-9]+)(?:/([0-9A-Za-z]+))?/?", path)
        if match:
            variant = f":{match.group(2).upper()}" if match.group(2) else ""
            return f"gmo_point:pathid:{match.group(1)}{variant}"
    for pattern in (
        r"/ad_details/(\d+)",
        r"/campaigns/details/(\d+)",
        r"/item/detail/itemid/(\d+)",
        r"/shopping/(\d+)",
        r"/service/item/(\d+)",
        r"/ad/(\d+)/show/",
        r"/reward/(\d+)",
        r"/ads?/(\d+)",
        r"/item/(\d+)",
        r"/detail/id/(\d+)",
    ):
        m = re.search(pattern, path, re.I)
        if m:
            return f"{source_id}:pathid:{m.group(1)}"

    return f"{source_id}:url:{exact}"

class EvidenceNode:
    def __init__(self, tag="", attrs=(), parent=None):
        self.tag, self.attrs, self.parent = tag, dict(attrs), parent
        self.children = []

    def text(self):
        if self.tag in {"script", "style", "noscript", "svg"}:
            return ""
        return " ".join(c.text() if isinstance(c, EvidenceNode) else c for c in self.children)

    def find(self, *, tag=None, ident=None, cls=None):
        found = []
        for child in self.children:
            if not isinstance(child, EvidenceNode):
                continue
            if ((tag is None or child.tag == tag)
                    and (ident is None or child.attrs.get("id") == ident)
                    and (cls is None or cls in child.attrs.get("class", "").split())):
                found.append(child)
            found.extend(child.find(tag=tag, ident=ident, cls=cls))
        return found


class EvidenceHTML(HTMLParser):
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input",
            "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self, raw):
        super().__init__(convert_charrefs=True)
        self.root = self.current = EvidenceNode()
        self.feed(raw)
        self.close()

    def handle_starttag(self, tag, attrs):
        node = EvidenceNode(tag, attrs, self.current)
        self.current.children.append(node)
        if tag not in self.VOID:
            self.current = node

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        node = self.current
        while node.parent is not None:
            if node.tag == tag:
                self.current = node.parent
                return
            node = node.parent

    def handle_data(self, data):
        self.current.children.append(data)


def evidence_text(node):
    return re.sub(r"\s+", " ", node.text()).strip()


def one(nodes):
    if len(nodes) != 1:
        raise ValueError("missing_or_ambiguous_offer_structure")
    return nodes[0]


WARAU_UNAVAILABLE_MARKER = "こちらのページは表示できません"


def warau_offer_id(url):
    p = urlparse(url)
    if (p.scheme != "https" or p.hostname not in {"www.warau.jp", "ssl.warau.jp"}
            or p.path != "/contents/point/pointEntrance.php"):
        raise ValueError("unexpected_offer_url")
    values = parse_qs(p.query, keep_blank_values=True).get("point_id", [])
    if len(values) != 1 or not re.fullmatch(r"[0-9]+", values[0]):
        raise ValueError("ambiguous_offer_identity")
    return values[0]


def exact_points(node):
    value = evidence_text(node)
    if not re.fullmatch(r"(?:[0-9]+|[1-9][0-9]{0,2}(?:,[0-9]{3})+)", value):
        raise ValueError("invalid_points")
    number = int(value.replace(",", ""))
    if not 0 < number < 1_000_000:
        raise ValueError("invalid_points")
    return number


def inspect_warau_offer(raw, requested_url, final_url, aliases):
    """Extract review evidence from observed Warau desktop StepUp markup only.

    No point-to-yen conversion or publication is authorized by this parser.
    Full terms must be reviewed; a matching summary is not a verified snapshot.
    """
    try:
        offer_id = warau_offer_id(requested_url)
        if warau_offer_id(final_url) != offer_id:
            raise ValueError("redirected_to_different_offer")
        doc = EvidenceHTML(raw).root
        canonical = one([n for n in doc.find(tag="link")
                         if "canonical" in n.attrs.get("rel", "").split()])
        if warau_offer_id(urljoin(final_url, canonical.attrs.get("href", ""))) != offer_id:
            raise ValueError("canonical_offer_mismatch")
        title = evidence_text(one(doc.find(tag="title")))
        if doc.find(cls="pointEntranceNone-Main") or "掲載終了のご案内" in title:
            return {"state": "unavailable", "reason": "source_offer_unavailable",
                    "offerId": offer_id}
        # A paused offer ("この広告は現在停止中のため、ご利用いただけません") is not ended.
        if not doc.find(ident="pointEntrancePointDetail") and any(
                "現在停止中" in evidence_text(node)
                for node in doc.find(cls="commonError-Paragraph")):
            return {"state": "unavailable", "reason": "source_offer_paused", "offerId": offer_id}
        # Since 2026-09 an ended offer keeps its canonical URL but renders only
        # the shared error body instead of the offer detail block.
        if not doc.find(ident="pointEntrancePointDetail") and any(
                evidence_text(node) == WARAU_UNAVAILABLE_MARKER
                for node in doc.find(cls="commonError-Paragraph")):
            return {"state": "unavailable", "reason": "source_offer_unavailable",
                    "offerId": offer_id, "unavailableMarker": WARAU_UNAVAILABLE_MARKER}
        root = one(doc.find(ident="pointEntrancePointDetail"))
        header = one(root.find(ident="innerEntranceBox"))
        name = evidence_text(one(header.find(cls="pointEntrance-Head_Title")))
        if not target_present(name, aliases):
            raise ValueError("offer_title_mismatch")
        platform = evidence_text(one(header.find(cls="pointEntrance-BannerBox_SpLabelText")))
        if platform not in {"iOS", "Android"}:
            raise ValueError("ambiguous_offer_platform")
        table = one(header.find(cls="sw-SurInfo_PtList"))
        steps = []
        for row in table.find(tag="tr"):
            cells = row.find(tag="td")
            if not cells:
                continue
            if len(cells) != 2:
                raise ValueError("incomplete_step_row")
            condition = evidence_text(one(row.find(cls="sw-SurInfo_PtListAcquirement")))
            if len(condition) < 4:
                raise ValueError("missing_step_condition")
            if evidence_text(one(row.find(cls="sw-PtUnit"))) != "pt":
                raise ValueError("unexpected_reward_unit")
            steps.append({"condition": condition,
                          "rewardPoints": exact_points(one(row.find(cls="sw-Pt")))})
        if not steps or len({s["condition"] for s in steps}) != len(steps):
            raise ValueError("missing_or_duplicate_steps")
        cumulative = one(header.find(cls="sw-SurInfo_PtListCumulative"))
        if evidence_text(one(cumulative.find(cls="sw-PtUnit"))) != "pt":
            raise ValueError("unexpected_reward_unit")
        total = exact_points(one(cumulative.find(cls="sw-Pt")))
        summary = one(header.find(ident="detailPointContainer"))
        if evidence_text(one(summary.find(cls="entrance-ptItem_PtInfo-unit"))) != "pt":
            raise ValueError("unexpected_reward_unit")
        if (sum(s["rewardPoints"] for s in steps) != total
                or exact_points(one(summary.find(cls="entrance-ptItem_PtInfo-point"))) != total):
            raise ValueError("step_total_mismatch")
        terms = evidence_text(one(root.find(ident="js_cautionDiv")))
        if not all(marker in terms for marker in ("獲得条件", "獲得対象外", "注意事項")):
            raise ValueError("incomplete_offer_terms")
        payload = {"offerId": offer_id, "name": name, "platform": platform,
                   "rewardPoints": total, "rewardUnit": "pt", "steps": steps,
                   "termsText": terms}
        fingerprint = hashlib.sha256(json.dumps(payload, ensure_ascii=False,
                                    sort_keys=True).encode("utf-8")).hexdigest()
        return {"state": "parsed", "parserVersion": "warau-stepup-v1",
                **payload, "evidenceFingerprint": fingerprint}
    except (ValueError, TypeError, RecursionError) as error:
        return {"state": "review_required", "reason": str(error)[:120]}


def chobirich_offer_id(url):
    p = urlparse(url)
    if (p.scheme != "https" or p.hostname not in {"www.chobirich.com", "chobirich.com"}
            or p.username is not None or p.password is not None or p.port not in {None, 443}):
        raise ValueError("unexpected_offer_url")
    match = re.fullmatch(r"/ad_details/([0-9]+)/?", p.path)
    if not match:
        raise ValueError("ambiguous_offer_identity")
    return match.group(1)


def evidence_lines(node):
    """Keep explicit line breaks for numbered conditions; ignore script content."""
    if node.tag == "br":
        return "\n"
    if node.tag in {"script", "style", "noscript", "svg"}:
        return ""
    return "".join(evidence_lines(c) if isinstance(c, EvidenceNode) else c for c in node.children)


def inspect_chobirich_offer(raw, requested_url, final_url, aliases):
    """Review-only parser for the observed numbered StepUp DOM variant.

    This does not authorize browser-backed collection or publication. Raw HTTP
    lacking the rendered yen summary or full terms must remain held for review.
    """
    try:
        offer_id = chobirich_offer_id(requested_url)
        if chobirich_offer_id(final_url) != offer_id:
            raise ValueError("redirected_to_different_offer")
        doc = EvidenceHTML(raw).root
        canonical = one([n for n in doc.find(tag="link")
                         if "canonical" in n.attrs.get("rel", "").split()])
        if chobirich_offer_id(urljoin(final_url, canonical.attrs.get("href", ""))) != offer_id:
            raise ValueError("canonical_offer_mismatch")
        root = one(doc.find(tag="main"))
        name = evidence_text(one(root.find(tag="h1")))
        if not target_present(name, aliases):
            raise ValueError("offer_title_mismatch")
        yen_node = one(root.find(ident="item_yen"))
        yen_match = re.fullmatch(r"\(最大([0-9,]+)円相当\)", evidence_text(yen_node).replace(" ", ""))
        if not yen_match:
            raise ValueError("missing_explicit_yen_total")
        total_yen = exact_points(EvidenceHTML(yen_match.group(1)).root)
        point_node = one([n for n in yen_node.parent.children
                          if isinstance(n, EvidenceNode) and n.tag == "p" and n is not yen_node])
        point_match = re.fullmatch(r"最大([0-9,]+)ポイント", evidence_text(point_node))
        if not point_match:
            raise ValueError("missing_explicit_point_total")
        total_points = exact_points(EvidenceHTML(point_match.group(1)).root)
        if total_points != total_yen:
            raise ValueError("source_reward_conversion_mismatch")
        os_labels = []
        for button in root.find(tag="button"):
            label = evidence_text(button)
            if label.startswith("QRコードを表示してスマホで利用する"):
                match = re.fullmatch(r"QRコードを表示してスマホで利用する\((Android|iOS)用\)", label)
                if not match:
                    raise ValueError("ambiguous_offer_platform")
                os_labels.append(match.group(1))
        if len(set(os_labels)) != 1:
            raise ValueError("ambiguous_offer_platform")
        requirement = one(root.find(cls="ad-requirement"))
        heading = evidence_text(one(requirement.find(tag="h2")))
        if not heading.startswith("獲得方法：") or "各ステップクリア" not in heading:
            raise ValueError("unsupported_achievement_method")
        paragraph = one(requirement.find(tag="p"))
        lines = [re.sub(r"\s+", " ", line).strip() for line in evidence_lines(paragraph).splitlines()]
        lines = [line for line in lines if line]
        steps, rest = [], []
        for line in lines:
            numbered = re.match(r"[0-9]+\.", line)
            if numbered:
                match = re.fullmatch(r"([1-9][0-9]*)\.\s*(.+)で([0-9,]+)pt", line)
                if not match or rest or int(match.group(1)) != len(steps) + 1:
                    raise ValueError("incomplete_numbered_steps")
                condition = match.group(2)
                if len(condition) < 4:
                    raise ValueError("missing_step_condition")
                steps.append({"condition": condition,
                              "rewardPoints": exact_points(EvidenceHTML(match.group(3)).root)})
            else:
                rest.append(line)
        if len(steps) < 2 or len({s["condition"] for s in steps}) != len(steps):
            raise ValueError("missing_or_duplicate_steps")
        if sum(s["rewardPoints"] for s in steps) != total_points:
            raise ValueError("step_total_mismatch")
        terms = "\n".join(lines)
        if not all(marker in "\n".join(rest) for marker in (
                "成果受付期限", "成果調査受付期限", "条件達成に関する注意事項", "却下条件")):
            raise ValueError("incomplete_offer_terms")
        payload = {"offerId": offer_id, "name": name, "platform": os_labels[0],
                   "rewardPoints": total_points, "rewardUnit": "pt", "observedRewardYen": total_yen,
                   "steps": steps, "termsText": terms}
        fingerprint = hashlib.sha256(json.dumps(payload, ensure_ascii=False,
                                    sort_keys=True).encode("utf-8")).hexdigest()
        return {"state": "parsed", "parserVersion": "chobirich-numbered-stepup-v1",
                **payload, "evidenceFingerprint": fingerprint}
    except (ValueError, TypeError, RecursionError) as error:
        return {"state": "review_required", "reason": str(error)[:120]}


def coincome_offer_id(url):
    p = urlparse(url)
    if (p.scheme != "https" or p.hostname != "cimcome.jp"
            or p.username is not None or p.password is not None or p.port not in {None, 443}):
        raise ValueError("unexpected_offer_url")
    match = re.fullmatch(r"/campaigns/details/([0-9]+)/?", p.path)
    if not match or p.query:
        raise ValueError("ambiguous_offer_identity")
    return match.group(1)


def inspect_coincome_offer(raw, requested_url, final_url, aliases):
    """Parse the current first-party COINCOME campaign detail structure.

    The live page binds offer identity, title, platform and current reward in
    dedicated sale nodes. A nested span may contain a previous/base reward
    during boosted campaigns, so only the direct text of the reward paragraph
    is accepted as the current displayed amount. StepUp pages are additionally
    checked by summing the per-step yen amounts.
    """
    try:
        offer_id = coincome_offer_id(requested_url)
        if coincome_offer_id(final_url) != offer_id:
            raise ValueError("redirected_to_different_offer")

        doc = EvidenceHTML(raw).root
        canonicals = [
            node for node in doc.find(tag="link")
            if "canonical" in node.attrs.get("rel", "").split()
        ]
        if len(canonicals) > 1:
            raise ValueError("missing_or_ambiguous_offer_structure")
        if canonicals:
            canonical_url = urljoin(final_url, canonicals[0].attrs.get("href", ""))
            if coincome_offer_id(canonical_url) != offer_id:
                raise ValueError("canonical_offer_mismatch")

        text = visible_text(raw)
        title_nodes = doc.find(cls="sale__title")
        if not title_nodes:
            if any(marker in text for marker in (
                "ページが見つかりません", "404 Not Found", "Not Found"
            )):
                return {
                    "state": "unavailable",
                    "reason": "source_offer_unavailable",
                    "offerId": offer_id,
                }
            raise ValueError("missing_or_ambiguous_offer_structure")
        title = evidence_text(one(title_nodes))
        title_key = normalized_text(title)
        alias_keys = [
            normalized_text(value)
            for value in aliases
            if str(value or "").strip()
        ]
        if not any(
            key and len(key) >= 4 and (key in title_key or title_key in key)
            for key in alias_keys
        ):
            raise ValueError("offer_title_mismatch")

        platform_match = re.match(r"^(iOS|Android)[ _：:・-]+", title, flags=re.I)
        if not platform_match:
            raise ValueError("ambiguous_offer_platform")
        platform = "iOS" if platform_match.group(1).casefold() == "ios" else "Android"
        name = re.sub(r"^(?:iOS|Android)[ _：:・-]+", "", title, flags=re.I).strip()

        reward_region = one(doc.find(cls="sale__up"))
        reward_paragraph = one(reward_region.find(tag="p"))
        direct_reward_text = re.sub(
            r"\s+",
            " ",
            "".join(
                child for child in reward_paragraph.children
                if isinstance(child, str)
            ),
        ).strip()
        reward_matches = re.findall(
            r"(?<![0-9,])([1-9][0-9]{0,2}(?:,[0-9]{3})+|[1-9][0-9]*)\s*円",
            direct_reward_text,
        )
        if len(reward_matches) != 1:
            raise ValueError("ambiguous_displayed_reward")
        reward_yen = int(reward_matches[0].replace(",", ""))
        if not 0 < reward_yen < 1_000_000:
            raise ValueError("invalid_displayed_reward")

        description_nodes = doc.find(cls="description")
        description = evidence_text(one(description_nodes)) if description_nodes else ""
        step_reward_yen = [
            int(value.replace(",", ""))
            for value in re.findall(
                r"STEP\s*[0-9]+\..*?【([0-9][0-9,]*)\s*円】",
                description,
                flags=re.I,
            )
        ]
        step_total_yen = sum(step_reward_yen) if step_reward_yen else None
        if step_reward_yen and step_total_yen != reward_yen:
            raise ValueError("step_total_mismatch")

        title_pos = text.find(title)
        condition_start = text.find("適用端末", max(0, title_pos))
        if condition_start < 0:
            raise ValueError("incomplete_offer_terms")
        condition_end_candidates = [
            value for value in (
                text.find("リンクをコピーする", condition_start),
                text.find("© COINCOME", condition_start),
            ) if value >= 0
        ]
        if not condition_end_candidates:
            raise ValueError("incomplete_offer_terms")
        terms = text[condition_start:min(condition_end_candidates)].strip()

        required = ("適用端末", "キャッシュバック条件", "承認条件", "否認条件")
        marker_positions = [terms.find(marker) for marker in required]
        if (
            any(position < 0 for position in marker_positions)
            or marker_positions != sorted(marker_positions)
        ):
            raise ValueError("incomplete_offer_terms")
        if not re.search(r"(?:[0-9]+\s*(?:日|時間)以内|翌日以内|当日中)", terms):
            raise ValueError("achievement_deadline_not_explicit")

        payload = {
            "offerId": offer_id,
            "name": name,
            "offerTitle": title,
            "platform": platform,
            "displayedRewardYen": reward_yen,
            "rewardUnit": "JPY-equivalent",
            "stepRewardYen": step_reward_yen,
            "stepTotalYen": step_total_yen,
            "headerText": f"{title} {direct_reward_text}".strip(),
            "termsText": terms,
        }
        fingerprint = hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return {
            "state": "parsed",
            "parserVersion": "coincome-detail-review-v2",
            **payload,
            "evidenceFingerprint": fingerprint,
            # Preserve the already-parsed bounded description for the stricter
            # publication layer; the legacy reward-only fingerprint is stable.
            "publicationStepText": description,
            "publicationStepFingerprint": hashlib.sha256(
                (fingerprint + "\n" + description).encode("utf-8")
            ).hexdigest(),
        }
    except (ValueError, TypeError, RecursionError) as error:
        return {"state": "review_required", "reason": str(error)[:120]}

def hapitas_offer_id(url):
    try:
        p = urlparse(str(url or ""))
        port = p.port
    except (TypeError, ValueError):
        raise ValueError("unexpected_offer_url")
    if (p.scheme != "https" or p.hostname not in {"hapitas.jp", "www.hapitas.jp"}
            or p.username is not None or p.password is not None
            or port not in {None, 443}):
        raise ValueError("unexpected_offer_url")
    match = re.fullmatch(
        r"/item/detail/itemid/([0-9]+)(?:/apn(?:/[A-Za-z0-9_-]+)?)?/?",
        p.path or "",
    )
    if not match:
        raise ValueError("unexpected_offer_url")
    if parse_qs(p.query, keep_blank_values=True):
        raise ValueError("ambiguous_offer_identity")
    return match.group(1)


def inspect_hapitas_offer(
        raw, requested_url, final_url, aliases,
        reviewed_platform="", publication_authorized=False):
    """Extract bounded current Hapitas evidence from one first-party item page.

    Hapitas repeats the item title in breadcrumbs/share chrome, so title
    uniqueness is not a safe current-page invariant. The reviewed v2 contract
    scopes the current reward to the first item-title through the first
    ポイント対象条件 header window, requires Hapitas' 1pt=1JPY marker,
    and cross-checks StepUp totals when steps are present. Platform is accepted
    only when explicit in the item title or supplied by the version-controlled
    reviewed offer-id registry.
    """
    try:
        offer_id = hapitas_offer_id(requested_url)
        if hapitas_offer_id(final_url) != offer_id:
            raise ValueError("redirected_to_different_offer")

        doc = EvidenceHTML(raw).root
        canonicals = [
            node for node in doc.find(tag="link")
            if "canonical" in node.attrs.get("rel", "").split()
        ]
        if len(canonicals) > 1:
            raise ValueError("missing_or_ambiguous_offer_structure")
        if canonicals:
            canonical = urljoin(final_url, canonicals[0].attrs.get("href", ""))
            if hapitas_offer_id(canonical) != offer_id:
                raise ValueError("canonical_offer_mismatch")

        title = evidence_text(one(doc.find(tag="h1")))
        if not target_present(title, aliases):
            raise ValueError("offer_title_mismatch")

        bodies = doc.find(tag="body")
        if len(bodies) != 1:
            raise ValueError("missing_or_ambiguous_offer_body")
        text = evidence_text(bodies[0])

        # The first body occurrence is the item header/breadcrumb region on the
        # reviewed desktop page. Repeated title mentions later in share/review
        # chrome are intentionally ignored.
        title_pos = text.find(title)
        if title_pos < 0:
            raise ValueError("missing_offer_header")
        target_pos = text.find("ポイント対象条件", title_pos)
        if target_pos <= title_pos or target_pos - title_pos > 4000:
            raise ValueError("missing_offer_header_boundary")
        header = text[title_pos:target_pos]

        if "この広告は終了しています" in header:
            unavailable_payload = {
                "offerId": offer_id,
                "name": title,
                "unavailableMarker": "この広告は終了しています",
            }
            fingerprint = hashlib.sha256(
                json.dumps(
                    unavailable_payload, ensure_ascii=False, sort_keys=True
                ).encode("utf-8")
            ).hexdigest()
            return {
                "state": "unavailable",
                "reason": "source_offer_unavailable",
                "parserVersion": "hapitas-detail-review-v2",
                **unavailable_payload,
                "evidenceFingerprint": fingerprint,
            }

        if not re.search(r"1\s*ポイント\s*[=＝]\s*1\s*円", text):
            raise ValueError("unit_conversion_review_required")

        # Bind reward to Hapitas' current-item CTA sentence. Related-OS cards
        # may contain other pt values in the same header and must never win by
        # position or magnitude.
        reward_matches = re.findall(
            r"(?:【ポイント獲得条件】の達成で|"
            r"インストール後、条件達成で|"
            r"アプリ複数条件達成で|"
            r"条件達成で)\s*"
            r"([1-9][0-9]{0,2}(?:,[0-9]{3})*|[1-9][0-9]*)\s*pt\b",
            header,
            re.I,
        )
        reward_values = {int(value.replace(",", "")) for value in reward_matches}
        if len(reward_values) != 1:
            raise ValueError("missing_or_ambiguous_displayed_reward")
        displayed_reward = next(iter(reward_values))
        if not (0 < displayed_reward <= 5_000_000):
            raise ValueError("invalid_displayed_reward")

        terms_start = target_pos
        # "レビュー" can be ordinary ad-description text immediately after
        # ポイント対象条件 (for example Tokyo Debunker), so it is not a safe
        # boundary. The reviewed footer marker is stable across both the legacy
        # and current Hapitas item layouts.
        terms_end_candidates = [
            pos for marker in ("ハピタスご利用前に必ずご確認ください",)
            if (pos := text.find(marker, terms_start + 1)) >= 0
        ]
        terms_end = min(terms_end_candidates) if terms_end_candidates else min(
            len(text), terms_start + 18000
        )
        terms = text[terms_start:terms_end].strip()

        # Hapitas currently has two first-party terms layouts:
        #   legacy: 【ポイント獲得条件】 / 獲得条件達成期限
        #   current StepUp: ▼成果条件 / 【成果受付期間】 /
        #                   【成果調査受付期間】
        # Require both a condition section and an explicit deadline/acceptance
        # section so description text alone can never become publishable terms.
        has_condition_section = bool(re.search(
            r"(?:ポイント獲得条件|(?:^|\s)▼?成果条件(?:\s|$))",
            terms,
        ))
        has_deadline_section = bool(re.search(
            r"(?:成果(?:調査)?受付(?:期間|期限)|獲得条件達成期限|"
            r"広告クリックから[^。\n]{0,80}?[0-9]+\s*日以内|"
            r"インストール(?:日から起算して|後)?[^。\n]{0,80}?[0-9]+\s*日以内)",
            terms,
        ))
        if not (has_condition_section and has_deadline_section):
            raise ValueError("incomplete_offer_terms")

        step_pairs = re.findall(
            r"STEP\s*([0-9]+)\s*[:：]?.*?で\s*([0-9][0-9,]*)\s*pt(?:\s*獲得)?",
            terms,
            re.I,
        )
        step_rewards = []
        if step_pairs:
            step_numbers = [int(step) for step, _ in step_pairs]
            if step_numbers != list(range(1, len(step_numbers) + 1)):
                raise ValueError("incomplete_or_duplicate_steps")
            step_rewards = [int(value.replace(",", "")) for _, value in step_pairs]
            if sum(step_rewards) != displayed_reward:
                raise ValueError("step_total_not_displayed_current_reward")

        title_platform = platform_hint(title)
        if title_platform == "iOS|Android":
            title_platform = ""
        registry_platform = str(reviewed_platform or "").strip()
        if registry_platform and registry_platform not in {"iOS", "Android"}:
            raise ValueError("invalid_reviewed_platform")
        if title_platform and title_platform not in {"iOS", "Android"}:
            title_platform = ""
        if title_platform and registry_platform and title_platform != registry_platform:
            raise ValueError("reviewed_platform_mismatch")
        platform = title_platform or registry_platform
        platform_provenance = (
            "source_title" if title_platform
            else ("reviewed_offer_registry" if registry_platform else "")
        )

        payload = {
            "offerId": offer_id,
            "name": title,
            "platform": platform,
            "platformProvenance": platform_provenance,
            "displayedCurrentRewardPoints": displayed_reward,
            "stepRewardPoints": step_rewards,
            "verifiedCurrentRewardPoints": displayed_reward,
            "verifiedCurrentRewardYen": displayed_reward,
            "rewardUnit": "Hapitas-pt",
            "sourcePointRate": "1pt=1JPY",
            "headerText": re.sub(r"\s+", " ", header).strip(),
            "termsText": terms[:12000],
            "publicationAuthorized": bool(
                publication_authorized
                and platform in {"iOS", "Android"}
                and registry_platform == platform
            ),
        }
        fingerprint = hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return {
            "state": "parsed",
            "parserVersion": "hapitas-detail-review-v2",
            **payload,
            "evidenceFingerprint": fingerprint,
        }
    except (ValueError, TypeError, RecursionError) as error:
        return {"state": "review_required", "reason": str(error)[:120]}


def pointtown_offer_id(url):
    try:
        p = urlparse(str(url or ""))
        port = p.port
    except (TypeError, ValueError):
        raise ValueError("unexpected_offer_url")
    if (p.scheme != "https" or p.hostname not in {"www.pointtown.com", "pointtown.com"}
            or p.username is not None or p.password is not None
            or port not in {None, 443}):
        raise ValueError("unexpected_offer_url")
    match = re.fullmatch(r"/item/([0-9]+)/?", p.path or "")
    if not match:
        raise ValueError("unexpected_offer_url")
    if parse_qs(p.query, keep_blank_values=True):
        raise ValueError("ambiguous_offer_identity")
    return match.group(1)


def inspect_pointtown_offer(raw, requested_url, final_url, aliases):
    """Build review-only evidence from a PointTown first-party item detail page."""
    try:
        offer_id = pointtown_offer_id(requested_url)
        if pointtown_offer_id(final_url) != offer_id:
            raise ValueError("redirected_to_different_offer")

        doc = EvidenceHTML(raw).root
        canonicals = [
            node for node in doc.find(tag="link")
            if "canonical" in node.attrs.get("rel", "").split()
        ]
        if len(canonicals) > 1:
            raise ValueError("missing_or_ambiguous_offer_structure")
        if canonicals:
            canonical = urljoin(final_url, canonicals[0].attrs.get("href", ""))
            if pointtown_offer_id(canonical) != offer_id:
                raise ValueError("canonical_offer_mismatch")

        title = evidence_text(one(doc.find(tag="h1")))
        title_match_provenance = ""
        if target_present(title, aliases):
            title_match_provenance = "exact_alias"
        else:
            # The current PointTown app-install listing visibly truncates some
            # long anchor labels with an ellipsis even though the linked detail
            # page contains the full title. Accept only a long normalized
            # prefix from an explicitly truncated listing hint, never an
            # arbitrary partial alias.
            title_key = normalized_game_title_key(title)
            for alias in aliases:
                raw_alias = html.unescape(str(alias or "")).strip()
                if raw_alias.endswith("…"):
                    prefix = raw_alias[:-1].rstrip()
                elif raw_alias.endswith("..."):
                    prefix = raw_alias[:-3].rstrip()
                else:
                    continue
                prefix_key = normalized_game_title_key(prefix)
                if len(prefix_key) >= 12 and title_key.startswith(prefix_key):
                    title_match_provenance = "truncated_listing_prefix"
                    break
            if not title_match_provenance:
                raise ValueError("offer_title_mismatch")

        text = visible_text(raw)
        if not re.search(r"1\s*ポイント\s*[=＝]\s*1\s*円", text):
            raise ValueError("unit_conversion_review_required")

        title_pos = text.find(title)
        if title_pos < 0:
            raise ValueError("missing_offer_header")
        condition_pos = text.find("ポイント獲得条件", title_pos)
        if condition_pos < 0:
            raise ValueError("missing_offer_header_boundary")
        header = text[title_pos:condition_pos]

        boundary_positions = [
            pos for token in ("初回利用限定", "友達紹介", "ポイント獲得時期", "予定ポイント反映")
            if (pos := header.find(token)) >= 0
        ]
        reward_region = header[:min(boundary_positions)] if boundary_positions else header[:1200]
        if re.search(
            r"で\s*[0-9][0-9,]*\s+[0-9][0-9,]*(?:\s|$)",
            reward_region,
        ):
            raise ValueError("missing_or_ambiguous_displayed_reward")
        reward_matches = re.findall(
            r"で\s*([1-9][0-9]{0,2}(?:,[0-9]{3})*|[1-9][0-9]*)\s*(?![%0-9])",
            reward_region,
        )
        rewards = [
            int(value.replace(",", ""))
            for value in reward_matches
            if 0 < int(value.replace(",", "")) <= 5_000_000
        ]
        unique_rewards = sorted(set(rewards))
        if len(unique_rewards) != 1:
            raise ValueError("missing_or_ambiguous_displayed_reward")
        reward_points = unique_rewards[0]

        terms_start = text.find("ポイント獲得条件", title_pos)
        service_start = text.find("サービスの説明", terms_start)
        if terms_start < 0 or service_start < 0 or service_start <= terms_start:
            raise ValueError("incomplete_offer_terms")
        terms = text[terms_start:service_start].strip()
        if not any(marker in terms for marker in (
            "獲得条件達成期限",
            "ポイント獲得時期",
            "ポイント獲得条件",
        )):
            raise ValueError("incomplete_offer_terms")

        os_labels = re.findall(
            r"(?<![A-Za-z])(iOS|Android)(?![A-Za-z])",
            title + " " + terms[:1500],
            re.I,
        )
        normalized_os = {"ios": "iOS", "android": "Android"}
        platforms = sorted({normalized_os[value.casefold()] for value in os_labels})
        platform = platforms[0] if len(platforms) == 1 else ""

        payload = {
            "offerId": offer_id,
            "name": title,
            "titleMatchProvenance": title_match_provenance,
            "platform": platform,
            "verifiedCurrentRewardPoints": reward_points,
            "verifiedCurrentRewardYen": reward_points,
            "rewardUnit": "PointTown-point",
            "sourcePointRate": "1pt=1JPY",
            "headerText": re.sub(r"\s+", " ", header).strip(),
            "termsText": terms[:12000],
            "publicationAuthorized": False,
        }
        fingerprint = hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return {
            "state": "parsed",
            "parserVersion": "pointtown-detail-review-v2",
            **payload,
            "evidenceFingerprint": fingerprint,
        }
    except (ValueError, TypeError, RecursionError) as error:
        return {"state": "review_required", "reason": str(error)[:120]}


def ecnavi_offer_id(url):
    try:
        p = urlparse(str(url or ""))
        port = p.port
    except (TypeError, ValueError):
        raise ValueError("unexpected_offer_url")
    if (p.scheme != "https" or p.hostname not in {"ecnavi.jp", "www.ecnavi.jp"}
            or p.username is not None or p.password is not None
            or port not in {None, 443}):
        raise ValueError("unexpected_offer_url")
    match = re.fullmatch(r"/ad/([0-9]+)/show/?", p.path or "")
    if not match:
        raise ValueError("unexpected_offer_url")
    query = parse_qs(p.query, keep_blank_values=True)
    if any(key != "frame" for key in query):
        raise ValueError("ambiguous_offer_identity")
    return match.group(1)


def inspect_ecnavi_offer(raw, requested_url, final_url, aliases):
    """Build strict review evidence from the current EC Navi detail page.

    Current EC Navi visible text inserts spaces around thousands separators,
    for example 4 , 500 ( 450 円分 ). Normalize only those numeric separators
    inside the bounded reward header. A reward is accepted only when exactly
    one displayed point candidate converts exactly to the displayed yen
    equivalent at EC Navi's first-party 10pts=1JPY rate. Floor/truncated
    displays such as 96pts -> 9円 therefore remain review-required.
    """
    try:
        offer_id = ecnavi_offer_id(requested_url)
        if ecnavi_offer_id(final_url) != offer_id:
            raise ValueError("redirected_to_different_offer")

        doc = EvidenceHTML(raw).root
        canonicals = [
            node for node in doc.find(tag="link")
            if "canonical" in node.attrs.get("rel", "").split()
        ]
        if len(canonicals) > 1:
            raise ValueError("missing_or_ambiguous_offer_structure")
        if canonicals:
            canonical = urljoin(final_url, canonicals[0].attrs.get("href", ""))
            if ecnavi_offer_id(canonical) != offer_id:
                raise ValueError("canonical_offer_mismatch")

        title = evidence_text(one(doc.find(tag="h1")))
        title_match_provenance = ""
        if target_present(title, aliases):
            title_match_provenance = "exact_alias"
        else:
            title_key = normalized_game_title_key(title)
            for alias in aliases:
                alias_key = normalized_game_title_key(html.unescape(str(alias or "")))
                if len(title_key) >= 4 and alias_key.startswith(title_key):
                    title_match_provenance = "listing_context_prefix"
                    break
            if not title_match_provenance:
                raise ValueError("offer_title_mismatch")

        text = visible_text(raw)
        if not re.search(r"10\s*pts?\.?\s*[=＝]\s*1\s*円", text, re.I):
            raise ValueError("unit_conversion_review_required")

        condition_pos = text.find("加算条件")
        if condition_pos < 0:
            raise ValueError("missing_offer_header_boundary")
        title_positions = [
            match.start()
            for match in re.finditer(re.escape(title), text)
            if match.start() < condition_pos
        ]
        if not title_positions:
            raise ValueError("missing_offer_header")
        # The title also occurs in head/meta prose. The final occurrence before
        # the actual 加算条件 is the item header tied to the reward display.
        start = max(title_positions)
        header = text[start:condition_pos]
        reward_region = header[len(title):].strip()

        def compact_numeric_separators(value):
            prior = None
            result = str(value or "")
            while result != prior:
                prior = result
                result = re.sub(
                    r"(?<=\d)\s*,\s*(?=\d{3}(?:\D|$))",
                    ",",
                    result,
                )
            return result

        normalized_reward = compact_numeric_separators(reward_region)
        yen_matches = [
            int(value.replace(",", ""))
            for value in re.findall(
                r"[（(]\s*([1-9][0-9]{0,2}(?:,[0-9]{3})*|[1-9][0-9]*)\s*円分\s*[）)]",
                normalized_reward,
            )
        ]
        if len(set(yen_matches)) != 1:
            raise ValueError("missing_or_ambiguous_yen_equivalent")
        displayed_yen = yen_matches[0]

        yen_marker = re.search(
            r"[（(]\s*[1-9][0-9,]*\s*円分\s*[）)]",
            normalized_reward,
        )
        if yen_marker is None:
            raise ValueError("missing_or_ambiguous_yen_equivalent")
        point_header = normalized_reward[:yen_marker.start()]
        point_candidates = sorted({
            int(value.replace(",", ""))
            for value in re.findall(
                r"(?<![0-9,])([1-9][0-9]{0,2}(?:,[0-9]{3})*|[1-9][0-9]*)(?![0-9,])",
                point_header,
            )
            if 0 < int(value.replace(",", "")) <= 5_000_000
        })
        if not point_candidates:
            raise ValueError("missing_displayed_points")

        exact_candidates = [
            amount for amount in point_candidates
            if amount % 10 == 0 and amount // 10 == displayed_yen
        ]
        if len(exact_candidates) != 1:
            raise ValueError("point_yen_conversion_mismatch")
        current_points = exact_candidates[0]

        condition_start = condition_pos
        detail_start = text.find("加算条件詳細", condition_start)
        if detail_start < 0:
            raise ValueError("incomplete_offer_terms")
        detail_end_candidates = [
            pos for marker in ("注意事項", "共通の注意事項")
            if (pos := text.find(marker, detail_start + 1)) >= 0
        ]
        if not detail_end_candidates:
            raise ValueError("incomplete_offer_terms")
        terms = text[condition_start:min(detail_end_candidates)].strip()
        if "加算時期" not in terms:
            raise ValueError("incomplete_offer_terms")

        os_labels = re.findall(
            r"(?<![A-Za-z])(iOS|Android)(?![A-Za-z])",
            title,
            re.I,
        )
        normalized_os = {"ios": "iOS", "android": "Android"}
        platforms = sorted({normalized_os[value.casefold()] for value in os_labels})
        platform = platforms[0] if len(platforms) == 1 else ""

        payload = {
            "offerId": offer_id,
            "name": title,
            "titleMatchProvenance": title_match_provenance,
            "platform": platform,
            "displayedPointCandidates": point_candidates,
            "displayedYenEquivalent": displayed_yen,
            "verifiedCurrentRewardPoints": current_points,
            "verifiedCurrentRewardYen": displayed_yen,
            "rewardUnit": "ECNavi-pt",
            "sourcePointRate": "10pt=1JPY",
            "headerText": re.sub(r"\s+", " ", header).strip(),
            "termsText": terms[:12000],
            "publicationAuthorized": False,
        }
        fingerprint = hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return {
            "state": "parsed",
            "parserVersion": "ecnavi-detail-review-v2",
            **payload,
            "evidenceFingerprint": fingerprint,
        }
    except (ValueError, TypeError, RecursionError) as error:
        return {"state": "review_required", "reason": str(error)[:120]}

def amefuri_offer_id(url):
    try:
        p = urlparse(str(url or ""))
        port = p.port
    except (TypeError, ValueError):
        raise ValueError("unexpected_offer_url")
    if (p.scheme != "https" or p.hostname not in {"www.amefri.net", "amefri.net"}
            or p.username is not None or p.password is not None
            or port not in {None, 443}):
        raise ValueError("unexpected_offer_url")
    match = re.fullmatch(r"/detail/id/([0-9]+)", p.path or "")
    if not match:
        raise ValueError("unexpected_offer_url")
    query = parse_qs(p.query, keep_blank_values=True)
    if any(key != "tracking" for key in query):
        raise ValueError("ambiguous_offer_identity")
    return match.group(1)


def inspect_amefuri_offer(raw, requested_url, final_url, aliases):
    """Build strict review evidence from the current Amefuri detail layout.

    Amefuri currently exposes both the former/base yen value and the boosted
    current yen value in the first-party offer header. Multi-step offers also
    expose every step in source points. The parser accepts the current reward
    only when the bounded offer header is unambiguous; for multi-step offers the
    summed points must additionally convert exactly at the displayed 10pt=1JPY
    rate and equal the largest displayed yen value.

    This parser is review/ranking evidence only. It never authorizes creation of
    a published row by itself.
    """
    try:
        offer_id = amefuri_offer_id(requested_url)
        if amefuri_offer_id(final_url) != offer_id:
            raise ValueError("redirected_to_different_offer")

        doc = EvidenceHTML(raw).root
        canonicals = [
            node for node in doc.find(tag="link")
            if "canonical" in node.attrs.get("rel", "").split()
        ]
        if len(canonicals) > 1:
            raise ValueError("missing_or_ambiguous_offer_structure")
        if canonicals:
            canonical = urljoin(final_url, canonicals[0].attrs.get("href", ""))
            if amefuri_offer_id(canonical) != offer_id:
                raise ValueError("canonical_offer_mismatch")

        heading_matches = []
        for node in doc.find(tag="h1"):
            value = evidence_text(node).strip()
            match = re.fullmatch(
                r"案件詳細[:：]\s*(.+?)\s*でポイントが貯まる",
                value,
            )
            if match:
                heading_matches.append(match.group(1).strip())
        if len(heading_matches) != 1:
            raise ValueError("missing_or_ambiguous_offer_structure")
        name = heading_matches[0]
        # Some Amefuri titles arrive double-escaped (for example "&amp;").
        # Normalize entities for identity matching while retaining the exact
        # first-party text shape everywhere else in the fingerprint.
        for _ in range(2):
            decoded = html.unescape(name)
            if decoded == name:
                break
            name = decoded
        if not target_present(name, aliases):
            raise ValueError("offer_title_mismatch")

        text = visible_text(raw)
        if not re.search(r"10\s*pt\s*[=＝]\s*1\s*円", text, re.I):
            raise ValueError("unit_conversion_review_required")

        header_start = text.find("アメフリ経由で登録すると")
        if header_start < 0:
            raise ValueError("missing_offer_header_boundary")
        reward_end_candidates = [
            pos for marker in ("成果条件", "反映目安", "承認目安", "広告提供元")
            if (pos := text.find(marker, header_start + 1)) >= 0
        ]
        if not reward_end_candidates:
            raise ValueError("missing_offer_header_boundary")
        reward_end = min(reward_end_candidates)
        if reward_end <= header_start:
            raise ValueError("missing_offer_header_boundary")
        reward_header = text[header_start:reward_end]

        condition_start = text.find("成果条件", header_start)
        condition_text = ""
        if condition_start >= 0:
            condition_end_candidates = [
                pos for marker in ("反映目安", "承認目安", "広告提供元")
                if (pos := text.find(marker, condition_start + 1)) >= 0
            ]
            condition_end = (
                min(condition_end_candidates)
                if condition_end_candidates
                else min(len(text), condition_start + 1200)
            )
            condition_text = re.sub(
                r"\s+", " ",
                text[condition_start + len("成果条件"):condition_end],
            ).strip()
        if not condition_text:
            raise ValueError("missing_offer_condition")

        displayed_yen = sorted({
            int(value.replace(",", ""))
            for value in re.findall(
                r"(?<![0-9,])([1-9][0-9]{0,2}(?:,[0-9]{3})*|[1-9][0-9]*)\s*円",
                reward_header,
            )
        })
        if not displayed_yen or len(displayed_yen) > 3:
            raise ValueError("ambiguous_displayed_reward")
        current_reward_yen = max(displayed_yen)

        offer_header_end = text.find("公式サイトを確認", reward_end)
        if offer_header_end < 0:
            offer_header_end = min(len(text), reward_end + 6000)
        platform_scope = name + " " + text[header_start:offer_header_end]
        os_labels = re.findall(
            r"(?<![A-Za-z])(iOS|Android)(?![A-Za-z])",
            platform_scope,
            re.I,
        )
        normalized_os = {"ios": "iOS", "android": "Android"}
        platforms = sorted({normalized_os[value.casefold()] for value in os_labels})
        if len(platforms) != 1:
            raise ValueError("ambiguous_offer_platform")
        platform = platforms[0]

        # The current page has a visible StepUp table only for multi-step offers.
        multi_match = re.search(
            r"(?:【|〖|\[)?多段階(?:】|〗|\])?",
            text[reward_end:offer_header_end],
        )
        step_points = []
        reward_mode = "Single"
        if multi_match:
            reward_mode = "StepUp"
            multi_start = reward_end + multi_match.start()
            multi_end_candidates = [
                pos for marker in ("多段階案件は", "ポイント獲得条件", "公式サイトを確認")
                if (pos := text.find(marker, multi_start + 1)) >= 0
            ]
            multi_end = min(multi_end_candidates) if multi_end_candidates else offer_header_end
            if multi_end <= multi_start:
                raise ValueError("missing_multistep_boundary")
            step_text = text[multi_start:multi_end]
            step_points = [
                int(value.replace(",", ""))
                for value in re.findall(
                    r"ステップ\s*[0-9]+.*?認証済\s*([0-9][0-9,]*)\s*pt\b",
                    step_text,
                    re.I,
                )
            ]
            if len(step_points) < 2:
                raise ValueError("incomplete_multistep_rewards")
            if any(value <= 0 for value in step_points):
                raise ValueError("invalid_multistep_reward")
            step_total_points = sum(step_points)
            if step_total_points % 10 != 0:
                raise ValueError("step_total_conversion_mismatch")
            if step_total_points // 10 != current_reward_yen:
                raise ValueError("step_total_not_displayed_current_reward")
        else:
            step_total_points = current_reward_yen * 10

        terms_start = text.find("ポイント獲得条件", offer_header_end)
        if terms_start < 0:
            terms_start = text.find("ポイント獲得条件", reward_end)
        if terms_start < 0:
            raise ValueError("incomplete_offer_terms")
        terms_end_candidates = [
            pos for marker in (
                "友達紹介のダウン報酬対象外です。",
                "広告案件のポイント付与に関するご質問",
                "他のユーザーが取り組んでいる案件もチェック",
            )
            if (pos := text.find(marker, terms_start + 1)) >= 0
        ]
        terms_end = min(terms_end_candidates) if terms_end_candidates else min(
            len(text), terms_start + 12000
        )
        terms = text[terms_start:terms_end].strip()
        if len(terms) > 12000:
            terms = terms[:12000]

        if "ポイント獲得条件" not in terms:
            raise ValueError("incomplete_offer_terms")
        if not any(marker in terms for marker in (
            "▼却下条件", "■却下条件", "【却下条件】", "却下条件",
        )):
            raise ValueError("incomplete_offer_terms")

        # Amefuri currently uses two valid condition layouts. Some networks put
        # the achievement conditions in the StepUp table / header and leave the
        # terms pane for investigation and rejection rules. Others repeat a
        # dedicated 承認条件/成果条件 section in the terms pane. Never infer a
        # condition from generic prose: a StepUp must have parsed steps, while a
        # single offer must expose a non-generic bounded 成果条件 value.
        terms_has_condition = any(marker in terms for marker in (
            "▼承認条件", "■承認条件", "【成果条件】", "成果地点①",
            "新規アプリインストール後",
        ))
        if reward_mode == "StepUp":
            if not step_points:
                raise ValueError("incomplete_offer_terms")
        elif condition_text in {"", "条件達成"} and not terms_has_condition:
            raise ValueError("incomplete_offer_terms")

        deadline_scope = terms + " " + condition_text
        if reward_mode == "StepUp":
            deadline_scope += " " + step_text
        achievement_deadline_explicit = bool(re.search(
            r"(?:成果到達期限[:：]?[^0-9]{0,20}[0-9]+\s*日以内|"
            r"達成期限[:：]?\s*[0-9]+\s*日以内|"
            r"広告クリックから[^。]{0,100}?[0-9]+\s*日以内|"
            r"インストール[^。]{0,100}?[0-9]+\s*(?:日|日間)(?:以内)?|"
            r"[0-9]+\s*日間\s*[（(][0-9]+\s*時間[）)]\s*以内|"
            r"[0-9]+\s*日以内)",
            deadline_scope,
        ))

        verified_points = (
            sum(step_points) if step_points else current_reward_yen * 10
        )
        if verified_points != current_reward_yen * 10:
            raise ValueError("yen_point_mismatch")

        payload = {
            "offerId": offer_id,
            "name": name,
            "platform": platform,
            "rewardMode": reward_mode,
            "displayedRewardYenCandidates": displayed_yen,
            "displayedCurrentRewardYen": current_reward_yen,
            "conditionText": condition_text,
            "achievementDeadlineExplicit": achievement_deadline_explicit,
            "stepRewardPoints": step_points,
            "stepTotalPoints": sum(step_points) if step_points else None,
            "verifiedCurrentRewardPoints": verified_points,
            "verifiedCurrentRewardYen": current_reward_yen,
            "rewardUnit": "JPY-equivalent",
            "sourcePointRate": "10pt=1JPY",
            "headerText": re.sub(r"\s+", " ", reward_header).strip(),
            "termsText": terms,
            "publicationAuthorized": False,
        }
        fingerprint = hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return {
            "state": "parsed",
            "parserVersion": "amefuri-detail-review-v2",
            **payload,
            "evidenceFingerprint": fingerprint,
            "publicationStepText": step_text if reward_mode == "StepUp" else "",
            "publicationStepFingerprint": hashlib.sha256(
                (fingerprint + "\n" + (step_text if reward_mode == "StepUp" else "")).encode("utf-8")
            ).hexdigest(),
        }
    except (ValueError, TypeError, RecursionError) as error:
        return {"state": "review_required", "reason": str(error)[:120]}

def moppy_offer_id(url):
    p = urlparse(url)
    if (p.scheme != "https" or p.hostname != "pc.moppy.jp"
            or p.username is not None or p.password is not None or p.port not in {None, 443}
            or p.path != "/ad/detail.php"):
        raise ValueError("unexpected_offer_url")
    query = parse_qs(p.query, keep_blank_values=True)
    if any(key not in {"site_id", "s_id", "track_ref"} for key in query):
        raise ValueError("ambiguous_offer_identity")
    track_ref = query.get("track_ref", [])
    if track_ref and (len(track_ref) != 1 or track_ref[0] != "category"):
        raise ValueError("ambiguous_offer_identity")
    values = []
    for key in ("site_id", "s_id"):
        values.extend(query.get(key) or [])
    if len(values) != 1 or not re.fullmatch(r"[0-9]+", values[0]):
        raise ValueError("ambiguous_offer_identity")
    return values[0]


def inspect_moppy_offer(raw, requested_url, final_url, aliases):
    """Parse current first-party Moppy detail evidence for ranking/review.

    Moppy's app catalog appends the reviewed track_ref=category navigation
    parameter to stable s_id detail identities. The current detail page exposes
    one dedicated current-point element plus one bounded terms section. StepUp
    offers that delegate tier conditions to POINT GET remain non-ranking.
    """
    try:
        offer_id = moppy_offer_id(requested_url)
        # An ended Moppy offer redirects to /timeerror.php ("こちらの広告は掲載期間が終了しています").
        final = urlparse(str(final_url or ""))
        if final.hostname == "pc.moppy.jp" and final.path == "/timeerror.php":
            return {"state": "unavailable", "reason": "source_offer_unavailable", "offerId": offer_id,
                    "unavailableMarker": "timeerror"}
        if moppy_offer_id(final_url) != offer_id:
            raise ValueError("redirected_to_different_offer")

        doc = EvidenceHTML(raw).root
        titles = [evidence_text(node) for node in doc.find(tag="h1")
                  if evidence_text(node)]
        titles = list(dict.fromkeys(titles))
        if len(titles) != 1:
            raise ValueError("missing_or_ambiguous_offer_structure")
        title = titles[0]

        if not target_present(title, aliases):
            title_key = normalized_game_title_key(title)
            matched = False
            for alias in aliases:
                alias_key = normalized_game_title_key(alias)
                # Current category cards can append condition/reward text after
                # the exact detail title. Accept only that one-way prefix shape.
                if len(title_key) >= 4 and alias_key.startswith(title_key):
                    matched = True
                    break
            if not matched:
                raise ValueError("offer_title_mismatch")

        title_platforms = sorted(set(re.findall(r"(iOS|Android)", title, re.I)))
        norm = {"ios": "iOS", "android": "Android"}
        platform_values = sorted({norm[x.casefold()] for x in title_platforms})
        platform = platform_values[0] if len(platform_values) == 1 else "unspecified"

        # Reward must come from the dedicated current-point element only.
        point_values = []
        for node in doc.find(tag="em", cls="a-item__point--now"):
            value = evidence_text(node)
            match = re.fullmatch(
                r"\s*([1-9][0-9]{0,2}(?:,[0-9]{3})+|[1-9][0-9]*)\s*P\s*",
                value,
            )
            if match:
                point_values.append(int(match.group(1).replace(",", "")))
        unique_rewards = sorted(set(point_values))
        if len(unique_rewards) != 1:
            raise ValueError("missing_or_ambiguous_current_reward")
        reward_points = unique_rewards[0]
        if not 0 < reward_points <= 5_000_000:
            raise ValueError("invalid_reward")

        # The reviewed current app page keeps the actual campaign rules inside
        # one tabbed main section. Binding to this container avoids generic
        # Moppy help text elsewhere on the page.
        terms_sections = []
        for node in doc.find(tag="section"):
            classes = set(node.attrs.get("class", "").split())
            if not {"m-section--main", "m-tabslider"} <= classes:
                continue
            value = evidence_text(node)
            has_condition = any(marker in value for marker in (
                "▼ポイント獲得条件", "■ポイント獲得条件", "■獲得条件",
                "【獲得条件】", "【獲得対象】", "成果受付期限",
                "新規アプリインストール後", "新規インストール後",
            ))
            if (
                has_condition
                and "広告概要" in value
                and any(marker in value for marker in (
                    "却下条件", "注意事項", "対象外", "ご注意点"
                ))
                and any(marker in value for marker in (
                    "お問い合わせ", "お問合せ", "広告主", "スポンサーサイト",
                    "成果調査受付期限",
                ))
            ):
                terms_sections.append(value)
        unique_sections = list(dict.fromkeys(terms_sections))
        if len(unique_sections) != 1:
            raise ValueError("incomplete_or_ambiguous_offer_terms")

        section_text = unique_sections[0]
        terms_end = section_text.find("広告概要")
        starts = [
            section_text.find(marker)
            for marker in (
                "▼ポイント獲得条件",
                "■ポイント獲得条件",
                "■獲得条件",
                "【獲得条件】",
                "【獲得対象】",
            )
        ]
        starts = [pos for pos in starts if 0 <= pos < terms_end]
        if starts:
            terms_start = min(starts)
        else:
            pr_marker = section_text.find("[PR]")
            strong_unheaded = (
                any(marker in section_text[:terms_end] for marker in (
                    "成果受付期限", "成果調査受付期限", "獲得条件達成期限"
                ))
                and any(marker in section_text[:terms_end] for marker in (
                    "新規アプリインストール後", "新規インストール後",
                    "成果となります", "報酬獲得となります",
                ))
            )
            if pr_marker >= 0 and strong_unheaded:
                terms_start = pr_marker
            else:
                raise ValueError("incomplete_offer_terms")
        if terms_end <= terms_start:
            raise ValueError("incomplete_offer_terms")
        terms = re.sub(r"\s+", " ", section_text[terms_start:terms_end]).strip()
        if len(terms) < 120:
            raise ValueError("incomplete_offer_terms")

        if not any(marker in terms for marker in (
            "却下条件", "注意事項", "成果対象外", "獲得対象外", "ポイント対象外",
        )):
            raise ValueError("incomplete_offer_terms")
        if not any(marker in terms for marker in (
            "お問い合わせ", "お問合せ", "広告主", "スポンサーサイト",
        )):
            raise ValueError("incomplete_offer_terms")

        downstream_required = bool(re.search(r"POINT\s*GET", terms, re.I))

        payload = {
            "offerId": offer_id,
            "name": title,
            "platform": platform,
            "displayedRewardPoints": reward_points,
            "displayedRewardYen": reward_points,
            "verifiedCurrentRewardYen": reward_points,
            "rewardUnit": "Moppy-P",
            "sourcePointRate": "1P=1JPY",
            "downstreamTermsRequired": downstream_required,
            "termsText": terms[:12000],
            "publicationAuthorized": False,
        }
        fingerprint = hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return {
            "state": "parsed",
            "parserVersion": "moppy-detail-review-v3",
            **payload,
            "evidenceFingerprint": fingerprint,
        }
    except (ValueError, TypeError, RecursionError) as error:
        return {"state": "review_required", "reason": str(error)[:120]}



def gendama_offer_id(url):
    """Return a stable numeric Gendama identity for reviewed legacy/current URLs."""
    try:
        p = urlparse(str(url or ""))
        port = p.port
    except (TypeError, ValueError):
        raise ValueError("unexpected_offer_url")
    if (p.scheme != "https" or p.hostname != "www.gendama.jp"
            or p.username is not None or p.password is not None
            or port not in {None, 443}):
        raise ValueError("unexpected_offer_url")

    query = parse_qs(p.query, keep_blank_values=True)
    if p.path == "/sp/client_detail":
        values = query.get("cd_client", [])
        if len(values) != 1 or not re.fullmatch(r"[0-9]+", values[0]):
            raise ValueError("ambiguous_offer_identity")
        if any(key not in {"cd_client", "rt"} for key in query):
            raise ValueError("unexpected_offer_url")
        for value in query.get("rt", []):
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,16}", value or ""):
                raise ValueError("unexpected_offer_url")
        return values[0]

    match = re.fullmatch(r"/service/item/([0-9]+)", p.path or "")
    if not match:
        raise ValueError("unexpected_offer_url")
    if any(key != "frame" for key in query):
        raise ValueError("unexpected_offer_url")
    return match.group(1)


def inspect_gendama_offer(raw, requested_url, final_url, aliases):
    """Extract ranking-only evidence from current/legacy Gendama detail pages.

    Current mobile pages are Shift_JIS and expose an exact pt + yen-equivalent
    pair inside one offer card. Reward values are never inferred from a base
    conversion. Platform remains unknown unless the exact first-party title,
    condition, or listing alias explicitly names iOS/Android.
    """
    try:
        offer_id = gendama_offer_id(requested_url)
        if gendama_offer_id(final_url) != offer_id:
            raise ValueError("redirected_to_different_offer")

        doc = EvidenceHTML(raw).root
        text = visible_text(raw)
        if "ページが見つかりません" in text or "掲載終了" in text:
            return {"state": "unavailable", "reason": "source_offer_unavailable",
                    "offerId": offer_id}

        title_nodes = doc.find(tag="title")
        title_text = evidence_text(one(title_nodes)) if title_nodes else ""
        current_name = re.sub(
            r"\s*の口コミ・評判[｜|].*$", "", title_text
        ).strip()
        h1_values = [evidence_text(node) for node in doc.find(tag="h1")
                     if evidence_text(node)]
        name = current_name or (h1_values[0] if len(h1_values) == 1 else "")
        if not name:
            raise ValueError("missing_offer_title")
        if not target_present(name, aliases):
            raise ValueError("offer_title_mismatch")

        pairs = {
            (int(points.replace(",", "")), int(yen.replace(",", "")))
            for points, yen in re.findall(
                r"([1-9][0-9]{0,2}(?:,[0-9]{3})*|[1-9][0-9]*)\s*pt\s*[（(]\s*"
                r"([1-9][0-9]{0,2}(?:,[0-9]{3})*|[1-9][0-9]*)\s*円相当\s*[）)]",
                text, re.I
            )
        }
        if len(pairs) != 1:
            raise ValueError("missing_or_ambiguous_yen_equivalent")
        reward_points, reward_yen = next(iter(pairs))
        if not (0 < reward_points < 5_000_000 and 0 < reward_yen < 1_000_000):
            raise ValueError("invalid_reward")

        condition_candidates = [
            evidence_text(node) for node in doc.find(cls="service_content")
            if 2 <= len(evidence_text(node)) <= 500
        ]
        if len(set(condition_candidates)) == 1:
            condition = condition_candidates[0]
        else:
            match = re.search(r"ポイント獲得条件\s*[（(]\s*(.+?)\s*[）)]", text)
            condition = re.sub(r"\s+", " ", match.group(1)).strip() if match else ""
        if len(condition) < 2:
            raise ValueError("missing_offer_condition")

        term_candidates = []
        positive_markers = (
            "成果受付期限", "成果調査受付期限", "ポイント付与条件",
            "ポイント付与受付期間", "獲得条件", "お問い合わせ受付期限",
        )
        rejection_markers = (
            "成果対象外", "却下条件", "獲得対象外", "注意事項", "ご注意点",
        )
        support_markers = (
            "広告主", "スポンサーサイト", "成果調査", "ポイント付与調査",
            "お問い合わせ", "問合せ",
        )
        for node in doc.find(cls="service_detail_p"):
            value = evidence_text(node)
            reviewed_shape = (
                any(marker in value for marker in positive_markers)
                and any(marker in value for marker in rejection_markers)
                and any(marker in value for marker in support_markers)
            )
            if len(value) >= 120 and reviewed_shape:
                term_candidates.append(value)
        unique_terms = list(dict.fromkeys(term_candidates))
        if len(unique_terms) != 1:
            raise ValueError("incomplete_or_ambiguous_offer_terms")
        terms = unique_terms[0]

        platform = platform_hint(" ".join([name, condition, *[
            str(alias or "") for alias in aliases
        ]]))
        if platform not in {"iOS", "Android", "iOS|Android"}:
            platform = "unknown"

        payload = {
            "offerId": offer_id,
            "name": name,
            "platform": platform,
            "displayedRewardPoints": reward_points,
            "displayedRewardYen": reward_yen,
            "rewardUnit": "JPY-equivalent",
            "condition": condition,
            "termsText": terms[:12000],
            "publicationAuthorized": False,
        }
        fingerprint = hashlib.sha256(json.dumps(
            payload, ensure_ascii=False, sort_keys=True
        ).encode("utf-8")).hexdigest()
        return {"state": "parsed", "parserVersion": "gendama-detail-review-v2",
                **payload, "evidenceFingerprint": fingerprint}
    except (ValueError, TypeError, RecursionError) as error:
        return {"state": "review_required", "reason": str(error)[:120]}

def powl_offer_id(url):
    try:
        parsed = urlparse(str(url or ""))
        port = parsed.port
    except (TypeError, ValueError):
        raise ValueError("unexpected_offer_url")
    if (parsed.scheme != "https" or parsed.hostname not in {"web.powl.jp"}
            or parsed.username is not None or parsed.password is not None
            or port not in {None, 443}):
        raise ValueError("unexpected_offer_url")
    match = re.fullmatch(r"/reward/([0-9]+)/?", parsed.path or "")
    if not match:
        raise ValueError("unexpected_offer_url")
    if parse_qs(parsed.query, keep_blank_values=True):
        raise ValueError("ambiguous_offer_identity")
    return match.group(1)


def inspect_powl_offer(raw, requested_url, final_url, aliases):
    """Build ranking-only evidence from Powl's current first-party reward card.

    The visible total is duplicated for responsive layouts inside one
    reward-parent container. Require every matching p.pt node to agree and
    ignore tier rewards, recommendations, and other numeric prose outside that
    container. Powl's reviewed base scale is 10pt=1JPY; fractional-yen totals
    are preserved to one decimal place. Publication stays disabled.
    """
    try:
        offer_id = powl_offer_id(requested_url)
        if powl_offer_id(final_url) != offer_id:
            raise ValueError("redirected_to_different_offer")

        doc = EvidenceHTML(raw).root
        canonicals = [
            node for node in doc.find(tag="link")
            if "canonical" in node.attrs.get("rel", "").split()
        ]
        if len(canonicals) > 1:
            raise ValueError("missing_or_ambiguous_offer_structure")
        if canonicals:
            canonical = urljoin(final_url, canonicals[0].attrs.get("href", ""))
            if powl_offer_id(canonical) != offer_id:
                raise ValueError("canonical_offer_mismatch")

        title_text = evidence_text(one(doc.find(tag="title")))
        name = re.sub(r"\s*[|｜]\s*Powl\s*$", "", title_text, flags=re.I).strip()
        if not name:
            raise ValueError("missing_offer_title")
        if not target_present(name, aliases):
            name_key = normalized_game_title_key(name)
            matched = False
            for alias in aliases:
                alias_key = normalized_game_title_key(html.unescape(str(alias or "")))
                if len(name_key) >= 4 and alias_key.startswith(name_key):
                    matched = True
                    break
            if not matched:
                raise ValueError("offer_title_mismatch")

        reward_parent = one(doc.find(cls="reward-parent"))
        point_values = []
        for node in reward_parent.find(cls="pt"):
            value = evidence_text(node).replace(" ", "")
            match = re.fullmatch(
                r"([1-9][0-9]{0,2}(?:,[0-9]{3})*|[1-9][0-9]*)pt",
                value,
                re.I,
            )
            if match:
                amount = int(match.group(1).replace(",", ""))
                if 0 < amount <= 5_000_000:
                    point_values.append(amount)
        unique_points = sorted(set(point_values))
        if len(unique_points) != 1:
            raise ValueError("missing_or_ambiguous_displayed_reward")
        reward_points = unique_points[0]

        condition = evidence_text(one(reward_parent.find(cls="results")))
        if len(condition) < 4:
            raise ValueError("missing_offer_condition")

        text = visible_text(raw)
        title_pos = text.find(name)
        terms_start = text.find("ポイント獲得条件", max(0, title_pos))
        description_start = text.find("広告の説明", terms_start) if terms_start >= 0 else -1
        if terms_start < 0 or description_start <= terms_start:
            raise ValueError("incomplete_offer_terms")
        terms = text[terms_start:description_start].strip()
        if len(terms) < 80 or not any(marker in terms for marker in (
            "承認条件", "成果条件", "新規インストール", "新規アプリインストール"
        )):
            raise ValueError("incomplete_offer_terms")
        if not any(marker in terms for marker in (
            "却下条件", "注意事項", "成果のお問い合わせ", "成果のお問合せ"
        )):
            raise ValueError("incomplete_offer_terms")

        platform = platform_hint(name)
        if platform not in {"iOS", "Android"}:
            raise ValueError("ambiguous_offer_platform")

        reward_yen = reward_points / 10
        if reward_yen.is_integer():
            reward_yen = int(reward_yen)
        else:
            reward_yen = round(reward_yen, 1)

        payload = {
            "offerId": offer_id,
            "name": name,
            "platform": platform,
            "displayedRewardPoints": reward_points,
            "verifiedCurrentRewardYen": reward_yen,
            "rewardUnit": "Powl-pt",
            "sourcePointRate": "10pt=1JPY",
            "conditionText": condition,
            "termsText": terms[:12000],
            "publicationAuthorized": False,
        }
        fingerprint = hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return {
            "state": "parsed",
            "parserVersion": "powl-detail-review-v1",
            **payload,
            "evidenceFingerprint": fingerprint,
        }
    except (ValueError, TypeError, RecursionError) as error:
        return {"state": "review_required", "reason": str(error)[:120]}


TRIMA_UUID_RE = (
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)


def nifty_offer_id(url):
    """Return the stable 12-character first-party Nifty campaign identity."""
    try:
        parsed = urlparse(str(url or ""))
        port = parsed.port
    except (TypeError, ValueError):
        raise ValueError("unexpected_offer_url")
    if (
        parsed.scheme != "https"
        or parsed.hostname not in {"api.point.nifty.com", "lifemedia.jp"}
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 443}
        or parse_qs(parsed.query, keep_blank_values=True)
    ):
        raise ValueError("unexpected_offer_url")
    match = re.fullmatch(r"/service/detail/([0-9A-Za-z]{12})/?", parsed.path or "")
    if not match:
        raise ValueError("unexpected_offer_url")
    return match.group(1).upper()


def _nifty_listing_cards(raw, base_url, source):
    """Parse only the reviewed Nifty smartphone-app result-card container."""
    try:
        root = EvidenceHTML(raw or "").root
    except (TypeError, ValueError, RecursionError):
        raise ValueError("invalid_listing_payload")
    cards = []
    for card in root.find(tag="li"):
        classes = set(card.attrs.get("class", "").split())
        if "alist-list" not in classes:
            continue

        link_rows = []
        for anchor in card.find(tag="a"):
            href = html.unescape(anchor.attrs.get("href", "")).strip()
            absolute = urljoin(base_url, href).split("#", 1)[0]
            if not source_host_allowed(absolute, source):
                continue
            try:
                offer_id = nifty_offer_id(absolute)
            except ValueError:
                continue
            link_rows.append((offer_id, absolute))
        unique_links = list(dict.fromkeys(link_rows))
        if len(unique_links) != 1:
            continue
        offer_id, detail_url = unique_links[0]

        titles = [
            evidence_text(node).strip()
            for node in card.find(tag="dt")
            if "ttl" in node.attrs.get("class", "").split()
            and evidence_text(node).strip()
        ]
        if len(titles) != 1 or not 2 <= len(titles[0]) <= 240:
            continue
        title = titles[0]

        rewards = []
        for node in card.find(cls="f-point"):
            match = re.fullmatch(
                r"(?:最大\s*)?([1-9][0-9]{0,2}(?:,[0-9]{3})*|[1-9][0-9]*)\s*P",
                evidence_text(node).strip(),
                re.I,
            )
            if match:
                value = int(match.group(1).replace(",", ""))
                if 0 < value <= 5_000_000:
                    rewards.append(value)
        rewards = list(dict.fromkeys(rewards))
        if len(rewards) != 1:
            continue

        descriptions = [
            evidence_text(node).strip()
            for node in card.find(tag="p")
            if "mod-sub" in node.attrs.get("class", "").split()
            and evidence_text(node).strip()
        ]
        description = descriptions[0][:900] if len(descriptions) == 1 else ""

        cards.append({
            "offerId": offer_id,
            "detailUrl": detail_url,
            "title": title,
            "rewardPoints": rewards[0],
            "description": description,
            "platformHint": platform_hint(title),
        })
    return cards


def nifty_listing_detail_identity_signature(raw, base_url, source, limit=5000):
    identities = []
    seen = set()
    for card in _nifty_listing_cards(raw, base_url, source):
        identity = offer_identity_key(card["detailUrl"], "nifty_point")
        if identity and identity not in seen:
            seen.add(identity)
            identities.append(identity)
        if len(identities) >= max(1, min(int(limit or 5000), 5000)):
            break
    return tuple(sorted(identities))


def _nifty_known_identities(targets):
    known = set()
    for target in targets or []:
        for url in (target.get("known_urls_by_source") or {}).get("nifty_point", []) or []:
            identity = offer_identity_key(url, "nifty_point")
            if identity:
                known.add(identity)
    return known


def _nifty_candidate(card, source):
    points = card["rewardPoints"]
    return {
        "source": "nifty_point",
        "sourceLabel": str(source.get("name") or "ニフティポイントクラブ"),
        "titleHint": card["title"],
        "descriptionHint": card["description"],
        "platformHint": card["platformHint"],
        "listingRewardPoints": points,
        "listingRewardText": f"{points:,} P",
        "firstPartyCandidateUrl": card["detailUrl"],
        "offerIdentity": offer_identity_key(card["detailUrl"], "nifty_point"),
        "discoveryEvidence": "first_party_smartphone_app_listing",
        "discoveryScope": str(
            source.get("new_game_discovery_scope")
            or source.get("coverage_scope")
            or "current_first_party_smartphone_app_listing"
        ),
        "fullCatalogObserved": source.get("full_catalog_discovery_enabled") is True,
        "candidateOnly": True,
        "firstPartyVerificationRequired": True,
        "autoCreateAuthorized": False,
        "publicationAuthorized": False,
    }


def discover_nifty_listing_candidates(raw, base_url, source, targets, limit=500):
    """Convert current Nifty smartphone-app cards into review-only candidates."""
    known_identities = _nifty_known_identities(targets)
    found = []
    seen = set()
    for card in _nifty_listing_cards(raw, base_url, source):
        identity = offer_identity_key(card["detailUrl"], "nifty_point")
        if not identity or identity in known_identities or identity in seen:
            continue
        if context_matches_known_game(card["title"], targets):
            continue
        seen.add(identity)
        found.append(_nifty_candidate(card, source))
        if len(found) >= max(1, min(int(limit or 500), 2000)):
            break
    return found


def discover_nifty_target_listing_candidates(raw, base_url, source, aliases, limit=8):
    """Find known-game Nifty cards using only the bounded smartphone-app card."""
    found = []
    for card in _nifty_listing_cards(raw, base_url, source):
        if not target_present(card["title"], aliases):
            continue
        item = _nifty_candidate(card, source)
        item["gameLabel"] = next(
            (str(value).strip() for value in aliases if str(value).strip()), ""
        )
        item["rewardYenHint"] = card["rewardPoints"]
        found.append(item)
        if len(found) >= max(1, min(int(limit or 8), 20)):
            break
    return found


def inspect_nifty_offer(raw, requested_url, final_url, aliases):
    """Verify current Nifty reward, platform, condition and first-party terms."""
    try:
        offer_id = nifty_offer_id(requested_url)
        if nifty_offer_id(final_url) != offer_id:
            raise ValueError("redirected_to_different_offer")

        try:
            root = EvidenceHTML(raw or "").root
        except (TypeError, ValueError, RecursionError):
            raise ValueError("invalid_offer_payload")

        titles = [
            evidence_text(node).strip()
            for node in root.find(tag="h1")
            if "contents__title" in node.attrs.get("class", "").split()
            and evidence_text(node).strip()
        ]
        if len(titles) != 1 or not 2 <= len(titles[0]) <= 240:
            raise ValueError("missing_offer_title")
        name = titles[0]
        if not target_present(name, aliases):
            name_key = normalized_game_title_key(name)
            alias_keys = [
                normalized_game_title_key(alias)
                for alias in aliases
                if str(alias or "").strip()
            ]
            if not any(
                key and len(key) >= 4
                and (key.startswith(name_key) or name_key.startswith(key))
                for key in alias_keys
            ):
                raise ValueError("offer_title_mismatch")

        text = visible_text(raw)
        standard_matches = re.findall(
            r"通常会員\s+(?:最大\s*)?([1-9][0-9,]*)\s*P\s*"
            r"\(\s*([1-9][0-9,]*)\s*円相当\s*\)",
            text,
            re.I,
        )
        reward_pairs = {
            (int(points.replace(",", "")), int(yen.replace(",", "")))
            for points, yen in standard_matches
            if 0 < int(points.replace(",", "")) <= 5_000_000
            and 0 < int(yen.replace(",", "")) <= 5_000_000
        }
        if len(reward_pairs) != 1:
            raise ValueError("ambiguous_standard_member_reward")
        points, yen = next(iter(reward_pairs))
        if points != yen:
            raise ValueError("point_yen_contract_mismatch")

        terms_start = text.find("獲得条件詳細")
        terms_end = text.find("ヘルプ", terms_start + 1) if terms_start >= 0 else -1
        if terms_start < 0:
            raise ValueError("missing_offer_terms")
        if terms_end < 0:
            terms_end = min(len(text), terms_start + 18000)
        terms = text[terms_start:terms_end].strip()
        if len(terms) < 120:
            raise ValueError("incomplete_offer_terms")
        for marker in ("対象端末", "ポイント付与NG条件", "問い合わせ"):
            if marker not in terms:
                raise ValueError("incomplete_offer_terms")

        condition_match = re.search(
            r"獲得条件詳細\s*(.+?)\s*対象端末",
            terms,
            re.S,
        )
        if not condition_match:
            raise ValueError("missing_offer_condition")
        condition = re.sub(r"\s+", " ", condition_match.group(1)).strip()
        if len(condition) < 4:
            raise ValueError("missing_offer_condition")

        platform_match = re.search(
            r"対象端末\s*(.+?)\s*必ずお読みください",
            terms,
            re.S,
        )
        if not platform_match:
            raise ValueError("missing_offer_platform")
        platform_text = re.sub(r"\s+", " ", platform_match.group(1)).strip()
        has_ios = bool(re.search(r"iOS|iPhone", platform_text, re.I))
        has_android = bool(re.search(r"Android", platform_text, re.I))
        if has_android and not has_ios:
            platform = "Android"
        elif has_ios and not has_android:
            platform = "iOS"
        elif has_ios and has_android:
            platform = "iOS|Android"
        else:
            raise ValueError("missing_offer_platform")

        payload_out = {
            "offerId": offer_id,
            "name": name,
            "platform": platform,
            "displayedRewardPoints": points,
            "verifiedCurrentRewardYen": yen,
            "rewardUnit": "Nifty-P",
            "sourcePointRate": "1P=1JPY",
            "conditionText": condition,
            "termsText": terms[:16000],
            "downstreamTermsRequired": False,
            "candidateOnly": True,
            "publicationAuthorized": False,
        }
        fingerprint = hashlib.sha256(
            json.dumps(payload_out, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return {
            "state": "parsed",
            "parserVersion": "nifty-point-detail-review-v1",
            **payload_out,
            "evidenceFingerprint": fingerprint,
        }
    except (ValueError, TypeError, RecursionError) as error:
        return {"state": "review_required", "reason": str(error)[:120]}


def gmo_point_offer_id(url):
    """Return stable first-party GMO Poikatsu program identity."""
    try:
        parsed = urlparse(str(url or ""))
        port = parsed.port
    except (TypeError, ValueError):
        raise ValueError("unexpected_offer_url")
    if (
        parsed.scheme != "https"
        or parsed.hostname not in {"colleee.net", "www.colleee.net"}
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 443}
        or parse_qs(parsed.query, keep_blank_values=True)
    ):
        raise ValueError("unexpected_offer_url")
    match = re.fullmatch(r"/programs/([0-9]+)(?:/([0-9A-Za-z]+))?/?", parsed.path or "")
    if not match:
        raise ValueError("unexpected_offer_url")
    return match.group(1) + (":" + match.group(2).upper() if match.group(2) else "")


def _gmo_point_listing_cards(raw, base_url, source):
    """Parse only reviewed GMO Poikatsu search result cards."""
    try:
        root = EvidenceHTML(raw or "").root
    except (TypeError, ValueError, RecursionError):
        raise ValueError("invalid_listing_payload")

    list_roots = [
        node for node in root.find(tag="ul")
        if "programs_list__list__wrap" in node.attrs.get("class", "").split()
    ]
    if len(list_roots) != 1:
        # An empty last page may omit the result list but still be a valid page.
        text = visible_text(raw)
        if "ゲームに関連する広告一覧" in text:
            return []
        raise ValueError("missing_or_ambiguous_listing_container")

    cards = []
    for card in list_roots[0].find(tag="li"):
        links = []
        for anchor in card.find(tag="a"):
            href = html.unescape(anchor.attrs.get("href", "")).strip()
            absolute = urljoin(base_url, href).split("#", 1)[0]
            if not source_host_allowed(absolute, source):
                continue
            try:
                offer_id = gmo_point_offer_id(absolute)
            except ValueError:
                continue
            links.append((offer_id, absolute))
        links = list(dict.fromkeys(links))
        if len(links) != 1:
            continue
        offer_id, detail_url = links[0]

        titles = [
            evidence_text(node).strip()
            for node in card.find(tag="p")
            if "programs_list__detail__txt" in node.attrs.get("class", "").split()
            and evidence_text(node).strip()
        ]
        titles = list(dict.fromkeys(titles))
        if len(titles) != 1 or not 2 <= len(titles[0]) <= 260:
            continue
        title = titles[0]

        conditions = []
        for dl in card.find(tag="dl"):
            if "programs_list__detail__chart" not in dl.attrs.get("class", "").split():
                continue
            for dd in dl.find(tag="dd"):
                value = evidence_text(dd).strip()
                if value:
                    conditions.append(value)
        conditions = list(dict.fromkeys(conditions))
        condition = conditions[0][:900] if len(conditions) == 1 else ""

        rewards = []
        for node in card.find(tag="p"):
            if "programs_list__detail__point" not in node.attrs.get("class", "").split():
                continue
            value = evidence_text(node).strip()
            match = re.fullmatch(r"([1-9][0-9]{0,2}(?:,[0-9]{3})*|[1-9][0-9]*)\s*P", value, re.I)
            if match:
                points = int(match.group(1).replace(",", ""))
                if 0 < points <= 5_000_000:
                    rewards.append(points)
        rewards = list(dict.fromkeys(rewards))
        if len(rewards) != 1:
            continue

        cards.append({
            "offerId": offer_id,
            "detailUrl": detail_url,
            "title": title,
            "condition": condition,
            "rewardPoints": rewards[0],
            "platformHint": platform_hint(title),
        })
    return cards


def _gmo_point_is_app_game_card(card):
    """Require an app-shaped signal before promoting keyword-search rows as game candidates."""
    platform = str((card or {}).get("platformHint") or "")
    if platform in {"iOS", "Android", "iOS|Android"}:
        return True
    condition = normalized_text((card or {}).get("condition") or "")
    return "アプリ" in condition and "インストール" in condition


def gmo_point_listing_detail_identity_signature(raw, base_url, source, limit=5000):
    identities = []
    seen = set()
    for card in _gmo_point_listing_cards(raw, base_url, source):
        identity = offer_identity_key(card["detailUrl"], "gmo_point")
        if identity and identity not in seen:
            seen.add(identity)
            identities.append(identity)
        if len(identities) >= max(1, min(int(limit or 5000), 5000)):
            break
    return tuple(sorted(identities))


def _gmo_point_known_identities(targets):
    known = set()
    for target in targets or []:
        for url in (target.get("known_urls_by_source") or {}).get("gmo_point", []) or []:
            identity = offer_identity_key(url, "gmo_point")
            if identity:
                known.add(identity)
    return known


def _gmo_point_candidate(card, source):
    points = card["rewardPoints"]
    return {
        "source": "gmo_point",
        "sourceLabel": str(source.get("name") or "GMOポイ活"),
        "titleHint": card["title"],
        "descriptionHint": card["condition"],
        "platformHint": card["platformHint"],
        "listingRewardPoints": points,
        "listingRewardText": f"{points:,} P",
        "firstPartyCandidateUrl": card["detailUrl"],
        "offerIdentity": offer_identity_key(card["detailUrl"], "gmo_point"),
        "discoveryEvidence": "first_party_game_keyword_listing",
        "discoveryScope": str(
            source.get("new_game_discovery_scope")
            or source.get("coverage_scope")
            or "full_paginated_game_keyword_listing"
        ),
        "fullCatalogObserved": source.get("full_catalog_discovery_enabled") is True,
        "candidateOnly": True,
        "firstPartyVerificationRequired": True,
        "autoCreateAuthorized": False,
        "publicationAuthorized": False,
    }


def discover_gmo_point_listing_candidates(raw, base_url, source, targets, limit=500):
    """Convert current GMO Poikatsu game-search cards into review-only candidates."""
    known_identities = _gmo_point_known_identities(targets)
    found = []
    seen = set()
    for card in _gmo_point_listing_cards(raw, base_url, source):
        identity = offer_identity_key(card["detailUrl"], "gmo_point")
        if not identity or identity in known_identities or identity in seen:
            continue
        if not _gmo_point_is_app_game_card(card):
            continue
        if context_matches_known_game(card["title"], targets):
            continue
        seen.add(identity)
        found.append(_gmo_point_candidate(card, source))
        if len(found) >= max(1, min(int(limit or 500), 2000)):
            break
    return found


def discover_gmo_point_target_listing_candidates(raw, base_url, source, aliases, limit=8):
    """Find known-game GMO cards using only bounded first-party search cards."""
    found = []
    for card in _gmo_point_listing_cards(raw, base_url, source):
        if not _gmo_point_is_app_game_card(card):
            continue
        if not target_present(card["title"], aliases):
            continue
        item = _gmo_point_candidate(card, source)
        item["gameLabel"] = next(
            (str(value).strip() for value in aliases if str(value).strip()), ""
        )
        item["rewardYenHint"] = card["rewardPoints"]
        found.append(item)
        if len(found) >= max(1, min(int(limit or 8), 20)):
            break
    return found


def inspect_gmo_point_offer(raw, requested_url, final_url, aliases):
    """Verify current GMO Poikatsu reward, OS and detailed achievement terms."""
    try:
        offer_id = gmo_point_offer_id(requested_url)
        if gmo_point_offer_id(final_url) != offer_id:
            raise ValueError("redirected_to_different_offer")

        try:
            root = EvidenceHTML(raw or "").root
        except (TypeError, ValueError, RecursionError):
            raise ValueError("invalid_offer_payload")

        canonicals = [
            node for node in root.find(tag="link")
            if "canonical" in node.attrs.get("rel", "").split()
        ]
        if len(canonicals) != 1:
            raise ValueError("missing_or_ambiguous_canonical")
        canonical = urljoin(final_url, canonicals[0].attrs.get("href", ""))
        if gmo_point_offer_id(canonical) != offer_id:
            raise ValueError("canonical_offer_mismatch")

        title_nodes = root.find(tag="title")
        titles = [evidence_text(node).strip() for node in title_nodes if evidence_text(node).strip()]
        titles = list(dict.fromkeys(titles))
        if len(titles) != 1:
            raise ValueError("missing_or_ambiguous_offer_title")
        title = titles[0]
        title_match = re.fullmatch(
            r"(.+?)\s*\|\s*ポイントサイトのGMOポイ活なら"
            r"([1-9][0-9]{0,2}(?:,[0-9]{3})*|[1-9][0-9]*)P還元",
            title,
        )
        if not title_match:
            raise ValueError("unexpected_offer_title")
        name = title_match.group(1).strip()
        title_points = int(title_match.group(2).replace(",", ""))

        descriptions = []
        for node in root.find(tag="meta"):
            if node.attrs.get("name", "").casefold() == "description":
                value = html.unescape(node.attrs.get("content", "")).strip()
                if value:
                    descriptions.append(value)
        descriptions = list(dict.fromkeys(descriptions))
        if len(descriptions) != 1:
            raise ValueError("missing_or_ambiguous_meta_description")
        desc = descriptions[0]
        desc_match = re.search(
            r"案件に参加すると、([1-9][0-9]{0,2}(?:,[0-9]{3})*|[1-9][0-9]*)"
            r"ポイントをプレゼント！1P=1円相当",
            desc,
        )
        if not desc_match:
            raise ValueError("missing_current_reward_contract")
        desc_points = int(desc_match.group(1).replace(",", ""))
        if title_points != desc_points:
            raise ValueError("reward_crosscheck_mismatch")
        points = title_points
        if not 0 < points <= 5_000_000:
            raise ValueError("invalid_reward")

        if not target_present(name, aliases):
            name_key = normalized_game_title_key(name)
            alias_keys = [
                normalized_game_title_key(alias)
                for alias in aliases if str(alias or "").strip()
            ]
            if not any(
                key and name_key and len(min(key, name_key, key=len)) >= 4
                and (key.startswith(name_key) or name_key.startswith(key))
                for key in alias_keys
            ):
                raise ValueError("offer_title_mismatch")

        platform = platform_hint(name)
        if platform not in {"iOS", "Android"}:
            raise ValueError("missing_offer_platform")

        term_sections = [
            node for node in root.find(tag="section")
            if {"program__tab__item", "condition"} <= set(node.attrs.get("class", "").split())
        ]
        if len(term_sections) != 1:
            raise ValueError("missing_or_ambiguous_offer_terms")
        terms = re.sub(r"\s+", " ", evidence_text(term_sections[0])).strip()
        if len(terms) < 180 or "ポイント獲得条件" not in terms:
            raise ValueError("incomplete_offer_terms")
        if not any(marker in terms for marker in (
            "対象外", "獲得対象外", "成果対象外", "ポイント配布の対象外"
        )):
            raise ValueError("incomplete_offer_terms")
        if not any(marker in terms for marker in ("問い合わせ", "お問い合わせ", "お問合せ")):
            raise ValueError("incomplete_offer_terms")

        condition_body = terms
        condition_body = re.sub(r"^.*?ポイント獲得条件\s*", "", condition_body, count=1)
        cut_positions = [
            pos for marker in ("【ポイント配布の対象外】", "■注意事項", "【注意事項】", "■獲得対象外条件")
            for pos in [condition_body.find(marker)] if pos > 0
        ]
        if cut_positions:
            condition_body = condition_body[:min(cut_positions)]
        condition = re.sub(r"\s+", " ", condition_body).strip(" ・")
        if len(condition) < 4:
            raise ValueError("missing_offer_condition")

        page_text = visible_text(raw)
        if not re.search(r"1\s*ポイント\s*=\s*1\s*円分", page_text):
            raise ValueError("missing_face_value_contract")

        payload_out = {
            "offerId": offer_id,
            "name": name,
            "platform": platform,
            "displayedRewardPoints": points,
            "verifiedCurrentRewardYen": points,
            "rewardUnit": "GMO-point",
            "sourcePointRate": "1P=1JPY",
            "conditionText": condition[:4000],
            "termsText": terms[:16000],
            "downstreamTermsRequired": False,
            "candidateOnly": True,
            "publicationAuthorized": False,
        }
        fingerprint = hashlib.sha256(
            json.dumps(payload_out, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return {
            "state": "parsed",
            "parserVersion": "gmo-point-detail-review-v1",
            **payload_out,
            "evidenceFingerprint": fingerprint,
        }
    except (ValueError, TypeError, RecursionError) as error:
        return {"state": "review_required", "reason": str(error)[:120]}


def trima_offer_id(url):
    """Return the stable UUID identity for one public first-party Trima offer."""
    try:
        parsed = urlparse(str(url or ""))
        port = parsed.port
    except (TypeError, ValueError):
        raise ValueError("unexpected_offer_url")
    if (
        parsed.scheme != "https"
        or parsed.hostname != "web.trip-mile.com"
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 443}
        or parse_qs(parsed.query, keep_blank_values=True)
    ):
        raise ValueError("unexpected_offer_url")
    match = re.fullmatch(r"/ad/(" + TRIMA_UUID_RE + r")/?", parsed.path or "")
    if not match:
        raise ValueError("unexpected_offer_url")
    return match.group(1).lower()


def trima_listing_start(url):
    """Validate the reviewed anonymous Trima app-category endpoint."""
    try:
        parsed = urlparse(str(url or ""))
        port = parsed.port
        query = parse_qs(parsed.query, keep_blank_values=True)
    except (TypeError, ValueError):
        raise ValueError("unexpected_listing_url")
    if (
        parsed.scheme != "https"
        or parsed.hostname != "web.trip-mile.com"
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 443}
        or parsed.path != "/api/ads/category"
        or set(query) != {"id", "limit", "start", "sortBy"}
        or query.get("id") != ["504"]
        or query.get("limit") != ["24"]
        or query.get("sortBy") != ["recommended"]
        or len(query.get("start") or []) != 1
        or not re.fullmatch(r"[0-9]{1,6}", query["start"][0])
    ):
        raise ValueError("unexpected_listing_url")
    start = int(query["start"][0])
    if start % 24 != 0:
        raise ValueError("unexpected_listing_url")
    return start


def _trima_listing_rows(raw, expected_start=None):
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        raise ValueError("invalid_listing_payload")
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise ValueError("invalid_listing_payload")
    results = data.get("results")
    count = data.get("count")
    limit = data.get("limit")
    start = data.get("start")
    category_id = data.get("categoryId")
    if (
        not isinstance(results, list)
        or any(not isinstance(row, dict) for row in results)
        or type(count) is not int
        or not 0 <= count <= 10000
        or type(limit) is not int
        or limit != 24
        or type(start) is not int
        or start < 0
        or start % 24 != 0
        or str(category_id) != "504"
        or len(results) > 24
        or (expected_start is not None and start != expected_start)
    ):
        raise ValueError("invalid_listing_payload")
    return results, count, start


def trima_listing_detail_identity_signature(raw, base_url, source, limit=5000):
    """Return stable offer UUIDs from one current first-party Trima JSON page."""
    try:
        start = trima_listing_start(base_url)
        rows, _, _ = _trima_listing_rows(raw, expected_start=start)
    except (ValueError, TypeError):
        return tuple()
    identities = []
    seen = set()
    for row in rows:
        offer_id = str(row.get("id") or "").strip()
        if not re.fullmatch(TRIMA_UUID_RE, offer_id):
            continue
        detail_url = f"https://web.trip-mile.com/ad/{offer_id.lower()}"
        if not source_host_allowed(detail_url, source):
            continue
        identity = offer_identity_key(detail_url, "trima")
        if not identity or identity in seen:
            continue
        seen.add(identity)
        identities.append(identity)
        if len(identities) >= max(1, min(int(limit or 5000), 5000)):
            break
    return tuple(sorted(identities))


def _trima_title_matches_aliases(title, aliases):
    if target_present(title, aliases):
        return True
    title_key = normalized_game_title_key(title)
    for alias in aliases or []:
        alias_key = normalized_game_title_key(alias)
        if (
            title_key
            and alias_key
            and min(len(title_key), len(alias_key)) >= 4
            and (title_key.startswith(alias_key) or alias_key.startswith(title_key))
        ):
            return True
    return False


def discover_trima_target_listing_candidates(raw, base_url, source, aliases, limit=8):
    """Find one known game in the reviewed first-party Trima category JSON."""
    start = trima_listing_start(base_url)
    rows, _, _ = _trima_listing_rows(raw, expected_start=start)
    found = []
    seen = set()
    for row in rows:
        offer_id = str(row.get("id") or "").strip()
        title = str(row.get("title") or "").strip()
        reward = row.get("reward")
        reward_unit = str(row.get("rewardUnit") or "").strip()
        if (
            not re.fullmatch(TRIMA_UUID_RE, offer_id)
            or not 2 <= len(title) <= 240
            or type(reward) is not int
            or not 0 < reward <= 50_000_000
            or reward_unit != "マイル"
            or not _trima_title_matches_aliases(title, aliases)
        ):
            continue
        detail_url = f"https://web.trip-mile.com/ad/{offer_id.lower()}"
        identity = offer_identity_key(detail_url, "trima")
        if not source_host_allowed(detail_url, source) or not identity or identity in seen:
            continue
        seen.add(identity)
        found.append({
            "source": "trima",
            "sourceLabel": str(source.get("name") or "トリマ"),
            "providerHint": "",
            "gameLabel": next(
                (str(x).strip() for x in aliases if str(x).strip()), title
            ),
            "platformHint": platform_hint(title),
            "rewardYenHint": "",
            "listingRewardText": f"{reward:,} マイル",
            "firstPartyCandidateUrl": detail_url,
            "offerIdentity": identity,
        })
        if len(found) >= max(1, min(int(limit or 8), 100)):
            break
    return found


def discover_trima_listing_candidates(raw, base_url, source, targets, limit=500):
    """Convert the full anonymous Trima app-category JSON into review candidates."""
    start = trima_listing_start(base_url)
    rows, _, _ = _trima_listing_rows(raw, expected_start=start)
    known_identities = set()
    for target in targets or []:
        for known_url in (
            (target.get("known_urls_by_source") or {}).get("trima", []) or []
        ):
            identity = offer_identity_key(known_url, "trima")
            if identity:
                known_identities.add(identity)

    found = []
    seen = set()
    for row in rows:
        offer_id = str(row.get("id") or "").strip()
        title = str(row.get("title") or "").strip()
        rule = str(row.get("rule") or "").strip()
        reward = row.get("reward")
        reward_unit = str(row.get("rewardUnit") or "").strip()
        if (
            not re.fullmatch(TRIMA_UUID_RE, offer_id)
            or not 2 <= len(title) <= 240
            or type(reward) is not int
            or not 0 < reward <= 50_000_000
            or reward_unit != "マイル"
        ):
            continue
        detail_url = f"https://web.trip-mile.com/ad/{offer_id.lower()}"
        identity = offer_identity_key(detail_url, "trima")
        if (
            not source_host_allowed(detail_url, source)
            or not identity
            or identity in known_identities
            or identity in seen
            or context_matches_known_game(title, targets)
        ):
            continue
        seen.add(identity)
        found.append({
            "source": "trima",
            "sourceLabel": str(source.get("name") or "トリマ"),
            "titleHint": title,
            "descriptionHint": rule[:700],
            "platformHint": platform_hint(title),
            "listingRewardPoints": reward,
            "listingRewardText": f"{reward:,} マイル",
            "firstPartyCandidateUrl": detail_url,
            "offerIdentity": identity,
            "discoveryEvidence": "first_party_json_listing",
            "discoveryScope": str(
                source.get("new_game_discovery_scope") or "unspecified"
            ),
            "fullCatalogObserved": source.get("full_catalog_discovery_enabled") is True,
            "candidateOnly": True,
            "firstPartyVerificationRequired": True,
            "autoCreateAuthorized": False,
            "publicationAuthorized": False,
        })
        if len(found) >= max(1, min(int(limit or 500), 2000)):
            break
    return found


def _trima_embedded_reward_values(raw, offer_id):
    values = set()
    patterns = (
        (
            r'\\"id\\":\\"' + re.escape(offer_id)
            + r'\\".{0,7000}?\\"reward\\":([0-9]+),\\"rewardUnit\\":\\"マイル\\"'
        ),
        (
            r'"id":"' + re.escape(offer_id)
            + r'".{0,7000}?"reward":([0-9]+),"rewardUnit":"マイル"'
        ),
    )
    for pattern in patterns:
        for match in re.finditer(pattern, str(raw or ""), re.S):
            value = int(match.group(1))
            if 0 < value <= 50_000_000:
                values.add(value)
    return values


def inspect_trima_offer(raw, requested_url, final_url, aliases):
    """Parse current public Trima detail evidence and displayed JPY equivalent."""
    try:
        offer_id = trima_offer_id(requested_url)
        if trima_offer_id(final_url) != offer_id:
            raise ValueError("redirected_to_different_offer")

        text = visible_text(raw)
        if "ページが見つかりません" in text or "掲載終了" in text:
            return {
                "state": "unavailable",
                "reason": "source_offer_unavailable",
                "offerId": offer_id,
            }

        doc = EvidenceHTML(raw).root
        title_nodes = doc.find(tag="title")
        if len(title_nodes) != 1:
            raise ValueError("missing_or_ambiguous_offer_title")
        title_text = evidence_text(title_nodes[0])
        name = re.sub(
            r"\s*[｜|]\s*ポイ活ならトリマ.*$", "", title_text
        ).strip()
        if not 2 <= len(name) <= 240:
            raise ValueError("missing_offer_title")
        if not _trima_title_matches_aliases(name, aliases):
            raise ValueError("offer_title_mismatch")

        terms_candidates = []
        for node in doc.find(tag="div") + doc.find(tag="section") + doc.find(tag="main"):
            value = evidence_text(node)
            if not 180 <= len(value) <= 30000:
                continue
            if "マイル獲得条件" not in value or "注意事項" not in value:
                continue
            if not any(marker in value for marker in (
                "獲得対象外", "報酬対象外", "却下",
            )):
                continue
            if not any(marker in value for marker in (
                "お問い合わせ", "お問合わせ", "広告主",
            )):
                continue
            terms_candidates.append(value)
        if not terms_candidates:
            raise ValueError("incomplete_offer_terms")
        terms = min(set(terms_candidates), key=len)

        terms_pos = text.find("マイル獲得条件")
        header = text[:terms_pos] if terms_pos > 0 else text[:6000]
        reward_matches = {
            (
                int(miles.replace(",", "")),
                int(low.replace(",", "")),
                int(high.replace(",", "")),
            )
            for miles, low, high in re.findall(
                r"([1-9][0-9,]*)\s*[（(]\s*"
                r"([1-9][0-9,]*)\s*〜\s*([1-9][0-9,]*)\s*"
                r"円相当\s*・\s*交換手数料含む\s*[）)]",
                header,
            )
        }
        if len(reward_matches) != 1:
            raise ValueError("missing_or_ambiguous_displayed_reward")
        reward_miles, yen_low, yen_high = next(iter(reward_matches))
        if yen_low != yen_high:
            raise ValueError("ambiguous_displayed_yen_range")
        reward_yen = yen_low
        if not (0 < reward_miles <= 50_000_000 and 0 < reward_yen <= 5_000_000):
            raise ValueError("invalid_reward")

        embedded_rewards = _trima_embedded_reward_values(raw, offer_id)
        if embedded_rewards != {reward_miles}:
            raise ValueError("embedded_reward_mismatch")

        condition_match = re.search(
            r"マイル獲得条件\s+(.{2,900}?)(?=\s*※|\s*■注意事項|"
            r"\s*獲得条件達成期限|\s*お問い合わせ受付期限)",
            terms,
        )
        condition = (
            re.sub(r"\s+", " ", condition_match.group(1)).strip()
            if condition_match else ""
        )
        if len(condition) < 2:
            raise ValueError("missing_offer_condition")

        platform = platform_hint(name)
        if platform not in {"iOS", "Android"}:
            platform = "unknown"

        payload = {
            "offerId": offer_id,
            "name": name,
            "platform": platform,
            "displayedRewardMiles": reward_miles,
            "displayedRewardYen": reward_yen,
            "verifiedCurrentRewardYen": reward_yen,
            "rewardUnit": "Trima-mile",
            "sourcePointRate": "first-party-displayed-yen-equivalent-exchange-fee-included",
            "conditionText": condition,
            "termsText": terms[:16000],
            "downstreamTermsRequired": False,
            "candidateOnly": True,
            "publicationAuthorized": False,
        }
        fingerprint = hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return {
            "state": "parsed",
            "parserVersion": "trima-detail-review-v1",
            **payload,
            "evidenceFingerprint": fingerprint,
        }
    except (ValueError, TypeError, RecursionError) as error:
        return {"state": "review_required", "reason": str(error)[:120]}


def mikoshi_offer_id(url):
    """Return the stable numeric identity for a first-party WEB MIKOSHI ad."""
    try:
        parsed = urlparse(str(url or ""))
        port = parsed.port
    except (TypeError, ValueError):
        raise ValueError("unexpected_offer_url")
    if (
        parsed.scheme != "https"
        or parsed.hostname != "web.mikoshi.jp"
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 443}
    ):
        raise ValueError("unexpected_offer_url")
    match = re.fullmatch(r"/v2/skyflag/ads/([0-9]+)/?", parsed.path or "")
    if not match or parse_qs(parsed.query, keep_blank_values=True):
        raise ValueError("unexpected_offer_url")
    return match.group(1)


def mikoshi_listing_platform(url):
    """Validate one reviewed anonymous OS-scoped Skyflag listing endpoint."""
    try:
        parsed = urlparse(str(url or ""))
        port = parsed.port
        query = parse_qs(parsed.query, keep_blank_values=True)
    except (TypeError, ValueError):
        raise ValueError("unexpected_listing_url")
    if (
        parsed.scheme != "https"
        or parsed.hostname != "web.mikoshi.jp"
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 443}
        or parsed.path != "/v2/skyflag/ads"
        or any(key not in {"os", "limit"} for key in query)
    ):
        raise ValueError("unexpected_listing_url")
    os_values = query.get("os") or []
    limit_values = query.get("limit") or []
    if (
        len(os_values) != 1
        or os_values[0] not in {"1", "2"}
        or len(limit_values) != 1
        or not re.fullmatch(r"[1-9][0-9]{0,3}", limit_values[0])
        or not 1 <= int(limit_values[0]) <= 2000
    ):
        raise ValueError("unexpected_listing_url")
    return "Android" if os_values[0] == "1" else "iOS"


def _mikoshi_listing_ads(raw):
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        raise ValueError("invalid_listing_payload")
    if not isinstance(payload, dict) or not isinstance(payload.get("ads"), list):
        raise ValueError("invalid_listing_payload")
    return payload["ads"]


def mikoshi_listing_detail_identity_signature(raw, base_url, source, limit=5000):
    """Return stable first-party identities from one current MIKOSHI JSON feed."""
    try:
        mikoshi_listing_platform(base_url)
        ads = _mikoshi_listing_ads(raw)
    except (ValueError, TypeError):
        return tuple()
    identities = []
    seen = set()
    for ad in ads:
        if not isinstance(ad, dict):
            continue
        offer_id = str(ad.get("id") or "")
        if not re.fullmatch(r"[0-9]+", offer_id):
            continue
        detail_url = f"https://web.mikoshi.jp/v2/skyflag/ads/{offer_id}"
        if not source_host_allowed(detail_url, source):
            continue
        identity = offer_identity_key(detail_url, "mikoshi")
        if not identity or identity in seen:
            continue
        seen.add(identity)
        identities.append(identity)
        if len(identities) >= max(1, min(int(limit or 5000), 5000)):
            break
    return tuple(sorted(identities))


def mikoshi_title_matches(name, aliases):
    """Same title rule as inspect_mikoshi_offer: alias contained, or a >=4-char key prefix."""
    if target_present(name, aliases):
        return True
    name_key = normalized_game_title_key(name)
    return any(
        key and len(key) >= 4 and name_key and (key.startswith(name_key) or name_key.startswith(key))
        for key in (normalized_game_title_key(a) for a in aliases if str(a or "").strip())
    )


def discover_mikoshi_target_listing_candidates(raw, base_url, source, aliases, limit=8):
    """Detail URLs of one catalog game in the anonymous MIKOSHI JSON feed (candidate only)."""
    platform = mikoshi_listing_platform(base_url)
    found, seen = [], set()
    for ad in _mikoshi_listing_ads(raw):
        if not isinstance(ad, dict):
            continue
        offer_id = str(ad.get("id") or "")
        name = str(ad.get("name") or "").strip()
        if not re.fullmatch(r"[0-9]+", offer_id) or not 2 <= len(name) <= 240:
            continue
        if not mikoshi_title_matches(name, aliases):
            continue
        detail_url = f"https://web.mikoshi.jp/v2/skyflag/ads/{offer_id}"
        if detail_url in seen or not source_host_allowed(detail_url, source):
            continue
        seen.add(detail_url)
        found.append({
            "source": "mikoshi",
            "sourceLabel": str(source.get("name") or "MIKOSHI"),
            "providerHint": "",
            "gameLabel": next((str(x).strip() for x in aliases if str(x).strip()), ""),
            "platformHint": platform,
            "rewardYenHint": "",
            "firstPartyCandidateUrl": detail_url,
        })
        if len(found) >= max(1, min(int(limit or 8), 8)):
            break
    return found


def discover_mikoshi_listing_candidates(raw, base_url, source, targets, limit=500):
    """Convert the anonymous first-party MIKOSHI JSON feed into review candidates."""
    platform = mikoshi_listing_platform(base_url)
    ads = _mikoshi_listing_ads(raw)
    known_identities = set()
    for target in targets or []:
        for known_url in (
            (target.get("known_urls_by_source") or {}).get("mikoshi", []) or []
        ):
            identity = offer_identity_key(known_url, "mikoshi")
            if identity:
                known_identities.add(identity)

    found = []
    seen = set()
    for ad in ads:
        if not isinstance(ad, dict):
            continue
        offer_id = str(ad.get("id") or "")
        name = str(ad.get("name") or "").strip()
        points = ad.get("point")
        description = visible_text(str(ad.get("description") or ""))
        if (
            not re.fullmatch(r"[0-9]+", offer_id)
            or not 2 <= len(name) <= 240
            or type(points) is not int
            or not 0 < points <= 5_000_000
        ):
            continue
        detail_url = f"https://web.mikoshi.jp/v2/skyflag/ads/{offer_id}"
        if not source_host_allowed(detail_url, source):
            continue
        identity = offer_identity_key(detail_url, "mikoshi")
        if not identity or identity in known_identities or identity in seen:
            continue
        if context_matches_known_game(name, targets):
            continue
        seen.add(identity)
        found.append({
            "source": "mikoshi",
            "sourceLabel": str(source.get("name") or "MIKOSHI"),
            "titleHint": name,
            "descriptionHint": description[:700],
            "platformHint": platform,
            "listingRewardPoints": points,
            "listingRewardText": f"{points:,} MIKOSHIポイント",
            "firstPartyCandidateUrl": detail_url,
            "offerIdentity": identity,
            "discoveryEvidence": "first_party_json_listing",
            "discoveryScope": str(
                source.get("new_game_discovery_scope") or "unspecified"
            ),
            "fullCatalogObserved": source.get("full_catalog_discovery_enabled") is True,
            "candidateOnly": True,
            "firstPartyVerificationRequired": True,
            "autoCreateAuthorized": False,
            "publicationAuthorized": False,
        })
        if len(found) >= max(1, min(int(limit or 500), 2000)):
            break
    return found


def inspect_mikoshi_offer(raw, requested_url, final_url, aliases):
    """Parse exact first-party MIKOSHI detail plus reviewed exchange-value JPY."""
    try:
        offer_id = mikoshi_offer_id(requested_url)
        if mikoshi_offer_id(final_url) != offer_id:
            raise ValueError("redirected_to_different_offer")
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            raise ValueError("invalid_offer_payload")
        if not isinstance(payload, dict) or str(payload.get("id") or "") != offer_id:
            raise ValueError("offer_identity_mismatch")

        name = str(payload.get("name") or "").strip()
        if not 2 <= len(name) <= 240:
            raise ValueError("missing_offer_title")
        if not target_present(name, aliases):
            name_key = normalized_game_title_key(name)
            alias_keys = [
                normalized_game_title_key(alias)
                for alias in aliases
                if str(alias or "").strip()
            ]
            if not any(
                key and len(key) >= 4
                and (key.startswith(name_key) or name_key.startswith(key))
                for key in alias_keys
            ):
                raise ValueError("offer_title_mismatch")

        if payload.get("platformType") != "PLATFORM_TYPE_APP":
            raise ValueError("unexpected_offer_type")
        ios = payload.get("isPublishIos") is True
        android = payload.get("isPublishAndroid") is True
        if ios == android:
            raise ValueError("ambiguous_offer_platform")
        platform = "iOS" if ios else "Android"

        points = payload.get("point")
        if type(points) is not int or not 0 < points <= 5_000_000:
            raise ValueError("invalid_reward")

        conversion_points = payload.get("conversionPoints")
        if not isinstance(conversion_points, list) or not conversion_points:
            raise ValueError("missing_conversion_steps")
        steps = []
        for expected_step, row in enumerate(conversion_points, start=1):
            if not isinstance(row, dict):
                raise ValueError("invalid_conversion_step")
            step = row.get("step")
            step_points = row.get("point")
            condition = str(row.get("name") or "").strip()
            if (
                type(step) is not int
                or step != expected_step
                or type(step_points) is not int
                or not 0 < step_points <= 5_000_000
                or len(condition) < 2
            ):
                raise ValueError("invalid_conversion_step")
            steps.append({
                "step": step,
                "condition": condition,
                "rewardPoints": step_points,
            })
        if sum(step["rewardPoints"] for step in steps) != points:
            raise ValueError("step_total_mismatch")

        descriptions = payload.get("descriptions")
        if not isinstance(descriptions, dict):
            raise ValueError("missing_offer_terms")
        terms = visible_text(str(descriptions.get("acquisitionCondition") or ""))
        if len(terms) < 180:
            raise ValueError("incomplete_offer_terms")
        if not any(marker in terms for marker in (
            "獲得条件達成期限", "成果受付期限", "広告クリックから",
            "新規アプリインストール",
        )):
            raise ValueError("incomplete_offer_terms")
        if "注意事項" not in terms:
            raise ValueError("incomplete_offer_terms")
        if not any(marker in terms for marker in (
            "獲得対象外", "成果対象外", "報酬対象外", "却下条件",
        )):
            raise ValueError("incomplete_offer_terms")
        if not any(marker in terms for marker in (
            "お問い合わせ", "お問合せ", "広告主",
        )):
            raise ValueError("incomplete_offer_terms")

        verified_yen = points
        payload_out = {
            "offerId": offer_id,
            "name": name,
            "platform": platform,
            "verifiedCurrentRewardPoints": points,
            "verifiedCurrentRewardYen": verified_yen,
            "rewardUnit": "MIKOSHI-point",
            "sourcePointRate": "1MIKOSHI-point=1JPY",
            "conversionEvidenceUrl": "https://www.atpress.ne.jp/news/334278",
            "conversionReviewedAt": "2026-09-25",
            "steps": steps,
            "conditionText": str(descriptions.get("cvCondition") or "").strip(),
            "termsText": terms[:16000],
            "downstreamTermsRequired": False,
            "candidateOnly": True,
            "publicationAuthorized": False,
        }
        fingerprint = hashlib.sha256(
            json.dumps(payload_out, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return {
            "state": "parsed",
            "parserVersion": "mikoshi-skyflag-detail-review-v3",
            **payload_out,
            "evidenceFingerprint": fingerprint,
        }
    except (ValueError, TypeError, RecursionError) as error:
        return {"state": "review_required", "reason": str(error)[:120]}


def kurashiru_reward_offer_id(url):
    """Return the stable numeric identity for current Kurashiru Reward ad URLs."""
    try:
        parsed = urlparse(str(url or ""))
        port = parsed.port
    except (TypeError, ValueError):
        raise ValueError("unexpected_offer_url")
    if (
        parsed.scheme != "https"
        or parsed.hostname not in {"www.rewards.kurashiru.com", "rewards.kurashiru.com"}
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 443}
    ):
        raise ValueError("unexpected_offer_url")
    match = re.fullmatch(r"/ads?/([0-9]+)/?", parsed.path or "")
    if not match:
        raise ValueError("unexpected_offer_url")
    if parse_qs(parsed.query, keep_blank_values=True):
        raise ValueError("ambiguous_offer_identity")
    return match.group(1)


def inspect_kurashiru_reward_offer(raw, requested_url, final_url, aliases):
    """Parse current first-party Kurashiru Reward evidence for ranking only."""
    try:
        offer_id = kurashiru_reward_offer_id(requested_url)
        if kurashiru_reward_offer_id(final_url) != offer_id:
            raise ValueError("redirected_to_different_offer")

        doc = EvidenceHTML(raw).root
        canonicals = [
            node for node in doc.find(tag="link")
            if "canonical" in node.attrs.get("rel", "").split()
        ]
        if len(canonicals) > 1:
            raise ValueError("missing_or_ambiguous_offer_structure")
        if canonicals:
            canonical = urljoin(final_url, canonicals[0].attrs.get("href", ""))
            if kurashiru_reward_offer_id(canonical) != offer_id:
                raise ValueError("canonical_offer_mismatch")

        titles = [
            evidence_text(node).strip()
            for node in doc.find(tag="h1")
            if evidence_text(node).strip()
        ]
        titles = list(dict.fromkeys(titles))
        if len(titles) != 1:
            raise ValueError("missing_or_ambiguous_offer_title")
        name = titles[0]

        if not target_present(name, aliases):
            name_key = normalized_game_title_key(name)
            matched = False
            for alias in aliases:
                alias_key = normalized_game_title_key(html.unescape(str(alias or "")))
                if len(name_key) >= 4 and (
                    alias_key.startswith(name_key) or name_key.startswith(alias_key)
                ):
                    matched = True
                    break
            if not matched:
                raise ValueError("offer_title_mismatch")

        # Bind current coins to the reviewed red current-reward span inside the
        # first-party "コイン獲得条件" box. Old promotional values use line-through.
        current_values = set()
        reward_boxes = []
        for node in doc.find(tag="div"):
            value = evidence_text(node)
            if "コイン獲得条件" not in value or "コイン還元" not in value:
                continue
            scoped = []
            for span in node.find(tag="span"):
                classes = set(span.attrs.get("class", "").split())
                if "line-through" in classes:
                    continue
                if not {"text-rs-red-main", "text-2xl"} <= classes:
                    continue
                raw_value = evidence_text(span)
                if re.fullmatch(r"[1-9][0-9]{0,2}(?:,[0-9]{3})+|[1-9][0-9]*", raw_value):
                    scoped.append(int(raw_value.replace(",", "")))
            if scoped:
                reward_boxes.append(value)
                current_values.update(scoped)

        if len(current_values) != 1:
            raise ValueError("missing_or_ambiguous_displayed_reward")
        reward_coins = next(iter(current_values))
        if not 0 < reward_coins <= 20_000_000:
            raise ValueError("invalid_reward")

        text = visible_text(raw)
        if not re.search(r"100\s*コイン\s*[=＝]\s*1\s*円\s*相当", text):
            raise ValueError("missing_current_coin_rate")

        reward_yen = reward_coins / 100
        if reward_yen.is_integer():
            reward_yen = int(reward_yen)
        else:
            reward_yen = round(reward_yen, 2)

        # Use the smallest visible DOM block containing the complete rule set,
        # avoiding global navigation/help text and unrelated recommendation cards.
        terms_candidates = []
        for node in doc.find(tag="div") + doc.find(tag="section"):
            value = evidence_text(node)
            if not 180 <= len(value) <= 20000:
                continue
            if "注意事項" not in value:
                continue
            if not any(marker in value for marker in (
                "成果受付期限", "獲得条件達成期限", "承認条件",
                "成果条件", "成果となります",
            )):
                continue
            if not any(marker in value for marker in (
                "却下条件", "成果対象外", "獲得対象外",
                "ポイント付与対象外", "報酬付与対象外", "報酬対象外",
            )):
                continue
            if not any(marker in value for marker in (
                "広告主", "スポンサーサイト", "成果調査", "お問い合わせ", "お問合せ",
            )):
                continue
            terms_candidates.append(value)
        if not terms_candidates:
            raise ValueError("incomplete_offer_terms")
        terms = min(terms_candidates, key=len)
        terms = re.sub(r"\s+", " ", terms).strip()

        condition = ""
        for box in reward_boxes:
            match = re.search(
                r"コイン獲得条件\s+(.{2,500}?)\s*で\s*(?:MAX\s+)?",
                box,
            )
            if match:
                condition = re.sub(r"\s+", " ", match.group(1)).strip()
                break
        if len(condition) < 2:
            raise ValueError("missing_offer_condition")

        platform = platform_hint(" ".join([name, *[str(alias or "") for alias in aliases]]))
        if platform not in {"iOS", "Android"}:
            platform = "unknown"

        payload = {
            "offerId": offer_id,
            "name": name,
            "platform": platform,
            "verifiedCurrentRewardCoins": reward_coins,
            "verifiedCurrentRewardYen": reward_yen,
            "rewardUnit": "Kurashiru-coin",
            "sourcePointRate": "100coin=1JPY",
            "conditionText": condition,
            "termsText": terms[:12000],
            "downstreamTermsRequired": False,
            "publicationAuthorized": False,
        }
        fingerprint = hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return {
            "state": "parsed",
            "parserVersion": "kurashiru-reward-detail-review-v2",
            **payload,
            "evidenceFingerprint": fingerprint,
        }
    except (ValueError, TypeError, RecursionError) as error:
        return {"state": "review_required", "reason": str(error)[:120]}


def inspect_detail(url, source, aliases, fetcher=None, provider_label_registry=None):
    raw, final_url = (fetcher or fetch_first_party)(url, source)
    structured_parsers = {
        "warau": inspect_warau_offer,
        "chobirich": inspect_chobirich_offer,
        "coincome": inspect_coincome_offer,
        "hapitas": inspect_hapitas_offer,
        "point_town": inspect_pointtown_offer,
        "ec_navi": inspect_ecnavi_offer,
        "amefuri": inspect_amefuri_offer,
        "moppy": inspect_moppy_offer,
        "gendama": inspect_gendama_offer,
        "powl": inspect_powl_offer,
        "kurashiru_reward": inspect_kurashiru_reward_offer,
        "mikoshi": inspect_mikoshi_offer,
        "trima": inspect_trima_offer,
        "nifty_point": inspect_nifty_offer,
        "gmo_point": inspect_gmo_point_offer,
    }
    if source.get("id") in structured_parsers:
        if source.get("id") == "hapitas":
            try:
                offer_id = hapitas_offer_id(url)
            except ValueError:
                offer_id = ""
            platform_registry = source.get("reviewed_platform_by_offer_id") or {}
            reviewed_platform = platform_registry.get(offer_id, "")
            evidence = inspect_hapitas_offer(
                raw, url, final_url, aliases,
                reviewed_platform=reviewed_platform,
                publication_authorized=(
                    source.get("reviewed_reward_refresh_enabled") is True
                    and bool(reviewed_platform)
                ),
            )
        else:
            evidence = structured_parsers[source["id"]](raw, url, final_url, aliases)

        if source.get("id") == "moppy" and evidence.get("state") == "parsed":
            labels = provider_label_registry
            if labels is None:
                try:
                    domains = load_offerwall_provider_registry()
                    labels = load_offerwall_provider_label_registry(
                        OFFERWALL_PROVIDERS, domains
                    )
                except (OSError, ValueError, TypeError):
                    labels = {}
            provider_candidates = offerwall_provider_candidates_from_text(
                evidence.get("termsText", ""), labels or {}
            )
            if provider_candidates:
                evidence = dict(evidence)
                evidence["downstreamTermsRequired"] = True
                evidence["downstreamProviderCandidates"] = provider_candidates
        if (source.get("id") == "warau" and evidence.get("state") == "parsed"
                and provider_label_registry):
            provider_candidates = offerwall_provider_candidates_from_text(
                evidence.get("name", ""), provider_label_registry
            )
            if len(provider_candidates) == 1:
                evidence = dict(evidence)
                evidence["providerId"] = provider_candidates[0]["providerId"]
                evidence["provider"] = provider_candidates[0]["providerName"]
            elif len(provider_candidates) > 1:
                evidence = dict(evidence)
                evidence["providerCandidates"] = provider_candidates
        return {"url": final_url, "sourceEvidence": evidence,
                "targetPresent": evidence["state"] == "parsed",
                "platform": evidence.get("platform", "")}
    text = visible_text(raw)
    if not target_present(text, aliases):
        return {"url": final_url, "targetPresent": False, "platform": "", "_text": text}
    strong, weak, generic = reward_candidates(text)
    return {
        "url": final_url,
        "targetPresent": True,
        "platform": platform_hint(text),
        "strongCandidates": strong[-8:],
        "weakCandidates": weak[-8:],
        "genericCandidates": generic[-12:],
        "_text": text,
    }


def published_row_fingerprint(row):
    """Bind approval to all published fields except the renewable check date."""
    values = {k: v for k, v in row.items() if k != "updatedAt"}
    return hashlib.sha256(json.dumps(values, ensure_ascii=False,
                                    sort_keys=True).encode("utf-8")).hexdigest()


def load_refresh_approvals():
    # This is a reviewed, version-controlled input, never generated from a run's
    # review queue. Missing approval is normal; malformed approval fails closed.
    path = POLICY.with_name("approved_offer_baselines.json")
    if not path.exists():
        return {}
    value = load_json(path)
    if (not isinstance(value, dict) or type(value.get("schemaVersion")) is not int
            or value["schemaVersion"] != 1 or not isinstance(value.get("approvals"), list)):
        raise ValueError("invalid_approval_registry")
    approvals = {}
    for item in value["approvals"]:
        if not isinstance(item, dict) or not isinstance(item.get("offerKey"), str) or not item["offerKey"]:
            raise ValueError("invalid_approval_entry")
        if item["offerKey"] in approvals:
            raise ValueError("duplicate_approval_key")
        approvals[item["offerKey"]] = item
    return approvals


def approved_refresh_reason(row, evidence, approval, checked_at):
    """Return a hold reason, or None for an exact, unexpired approved baseline.

    Approval is an explicit maintainer decision about the full source conditions
    AND the published summary. Parsing or equality alone must never create it.
    """
    if not isinstance(approval, dict) or approval.get("approved") is not True:
        return "baseline_approval_required"
    if row.get("site") != "warau" or row.get("verified") != "true":
        return "published_row_not_verified"
    if evidence.get("state") != "parsed" or evidence.get("parserVersion") != "warau-stepup-v1":
        return "source_evidence_not_supported"
    if (approval.get("offerKey") != row.get("offerKey") or approval.get("game") != row.get("game")
            or approval.get("source") != "warau" or not isinstance(approval.get("reviewedBy"), str)
            or not approval["reviewedBy"].strip()):
        return "approval_identity_mismatch"
    try:
        if (warau_offer_id(row["url"]) != evidence.get("offerId")
                or warau_offer_id(row["sourceUrl"]) != evidence.get("offerId")):
            return "approval_identity_mismatch"
        now = datetime.fromisoformat(checked_at)
        reviewed = datetime.fromisoformat(approval["reviewedAt"])
        expires = datetime.fromisoformat(approval["expiresAt"])
        if any(x.tzinfo is None for x in (now, reviewed, expires)) or not reviewed <= now < expires:
            return "approval_expired_or_invalid_time"
        deadline = row.get("deadline", "")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", deadline):
            if datetime.fromisoformat(deadline).date() < now.astimezone(timezone(timedelta(hours=9))).date():
                return "published_deadline_expired"
    except (KeyError, ValueError, TypeError):
        return "approval_expired_or_invalid_identity"
    if row.get("platform") != evidence.get("platform"):
        return "approved_platform_changed"
    if approval.get("publishedRowFingerprint") != published_row_fingerprint(row):
        return "published_row_changed_since_approval"
    if (approval.get("parserVersion") != evidence.get("parserVersion")
            or approval.get("evidenceFingerprint") != evidence.get("evidenceFingerprint")):
        return "source_terms_changed_since_approval"
    # Reviewed Warau base face-value conversion only; not redemption fees/miles.
    rate = approval.get("unitConversion")
    if (not isinstance(rate, dict) or rate.get("sourceUnit") != "pt" or rate.get("targetUnit") != "JPY"
            or type(rate.get("yenPerPoint")) is not int or rate["yenPerPoint"] != 1
            or rate.get("evidenceUrl") != "https://www.warau.jp/help/qa/128/"
            or evidence.get("rewardUnit") != "pt"):
        return "unit_conversion_review_required"
    reward = str(row.get("reward", ""))
    if not re.fullmatch(r"[1-9][0-9]*", reward) or int(reward) != evidence.get("rewardPoints"):
        return "approved_reward_changed"
    return None


def load_offerwall_provider_registry(path=OFFERWALL_PROVIDERS):
    """Return exact presence-domain -> reviewed provider metadata.

    The provider registry is review metadata only. Unsupported or unsafe
    retrieval contracts are rejected rather than normalized heuristically.
    """
    if not path.exists():
        return {}
    value = load_json(path)
    if (not isinstance(value, dict) or value.get("schemaVersion") != 1
            or not isinstance(value.get("providers"), list)):
        raise ValueError("invalid_offerwall_provider_registry")
    by_domain = {}
    provider_ids = set()
    for item in value["providers"]:
        if not isinstance(item, dict):
            raise ValueError("invalid_offerwall_provider_entry")
        provider_id = item.get("id")
        if (not isinstance(provider_id, str)
                or not re.fullmatch(r"[a-z][a-z0-9_]{1,63}", provider_id)
                or provider_id in provider_ids):
            raise ValueError("invalid_or_duplicate_offerwall_provider_id")
        provider_ids.add(provider_id)
        if (item.get("retrievalMode") != "presence_only"
                or item.get("followExternalLinks") is not False
                or item.get("persist") != "provider_domain_only"):
            raise ValueError("unsafe_offerwall_provider_contract")
        domains = item.get("presenceDomains")
        if not isinstance(domains, list) or not domains:
            raise ValueError("missing_offerwall_provider_domains")
        for raw_domain in domains:
            domain = str(raw_domain or "").lower().strip()
            if (not re.fullmatch(r"[a-z0-9.-]+", domain)
                    or domain.startswith(".") or domain.endswith(".")
                    or ".." in domain or domain in by_domain):
                raise ValueError("invalid_or_duplicate_offerwall_provider_domain")
            by_domain[domain] = {
                "providerId": provider_id,
                "providerName": str(item.get("name") or provider_id),
                "domain": domain,
                "retrievalMode": "presence_only",
            }
    return by_domain


def offerwall_provider_candidates(domains, registry):
    candidates = []
    for domain in domains:
        item = registry.get(domain)
        if item is not None:
            candidates.append(dict(item))
    return candidates


def load_offerwall_provider_label_registry(path, domain_registry):
    """Build reviewed first-party text labels -> provider metadata.

    Labels are optional review hints. They never authorize a provider request.
    """
    if not path.exists():
        return {}
    value = load_json(path)
    providers = value.get("providers") if isinstance(value, dict) else None
    if not isinstance(providers, list):
        raise ValueError("invalid_offerwall_provider_registry")
    labels = {}
    for item in providers:
        raw_labels = item.get("firstPartyLabels") or []
        if not raw_labels:
            continue
        if not isinstance(raw_labels, list):
            raise ValueError("invalid_offerwall_provider_labels")
        domains = item.get("presenceDomains") or []
        metadata = next((domain_registry.get(str(d).lower().strip()) for d in domains
                         if domain_registry.get(str(d).lower().strip()) is not None), None)
        if metadata is None:
            raise ValueError("provider_label_without_reviewed_domain")
        for raw_label in raw_labels:
            label = normalized_text(raw_label)
            if len(label) < 4 or label in labels:
                raise ValueError("invalid_or_duplicate_offerwall_provider_label")
            labels[label] = dict(metadata)
    return labels


def offerwall_provider_candidates_from_text(text, label_registry):
    hay = normalized_text(text)
    candidates = []
    seen = set()
    for label, metadata in label_registry.items():
        provider_id = metadata.get("providerId")
        if label in hay and provider_id not in seen:
            seen.add(provider_id)
            candidates.append(dict(metadata))
    return candidates


def build_existing_game_candidate_queue(review_items, checked_at):
    """Persist only bounded, review-safe existing-game price/offer candidates."""
    allowed_reasons = {
        "reward_change_candidate",
        "moppy_shell_reward_change_candidate",
        "first_party_existing_game_new_offer_candidate",
        "first_party_existing_game_reward_change_candidate",
        "first_party_existing_game_reward_verified",
    }
    items = []
    seen = set()
    for raw in review_items or []:
        if not isinstance(raw, dict):
            continue
        reason = str(raw.get("reason") or "")
        if reason not in allowed_reasons:
            continue
        source = str(raw.get("source") or "")
        game = str(raw.get("game") or "")
        url = str(raw.get("url") or "")
        identity = offer_identity_key(url, source) if url else ""
        key = (game, source, identity or exact_url_key(url), reason)
        if key in seen:
            continue
        seen.add(key)

        evidence = raw.get("sourceEvidence") if isinstance(raw.get("sourceEvidence"), dict) else {}
        item = {
            "game": game,
            "source": source,
            "url": url,
            "offerIdentity": identity,
            "reason": reason,
            "storedReward": raw.get("storedReward"),
            "detectedReward": raw.get("detectedReward"),
            "platformHint": raw.get("platformHint") or evidence.get("platform") or "",
            "parserVersion": str(evidence.get("parserVersion") or ""),
            "evidenceFingerprint": str(evidence.get("evidenceFingerprint") or ""),
            "checkedAt": str(raw.get("checkedAt") or checked_at),
            "candidateOnly": True,
            "firstPartyVerificationRequired": True,
            "autoCreateAuthorized": False,
            "publicationAuthorized": False,
        }
        items.append(item)

    priority = {
        "first_party_existing_game_reward_change_candidate": 0,
        "moppy_shell_reward_change_candidate": 1,
        "reward_change_candidate": 2,
        "first_party_existing_game_new_offer_candidate": 3,
        "first_party_existing_game_reward_verified": 4,
    }
    items.sort(key=lambda item: (
        priority.get(item["reason"], 99),
        item["game"],
        item["source"],
        item["offerIdentity"],
    ))
    return {
        "phase": "DIRECT_EXISTING_GAME_CANDIDATE_QUEUE_V1",
        "checkedAt": checked_at,
        "candidateOnly": True,
        "firstPartyVerificationRequired": True,
        "autoCreateAuthorized": False,
        "publicationAuthorized": False,
        "count": len(items),
        "rewardChangeCount": sum(
            1 for item in items
            if item["reason"] in {
                "reward_change_candidate",
                "moppy_shell_reward_change_candidate",
                "first_party_existing_game_reward_change_candidate",
            }
        ),
        "newOfferCount": sum(
            1 for item in items
            if item["reason"] == "first_party_existing_game_new_offer_candidate"
        ),
        "verifiedSameRewardCount": sum(
            1 for item in items
            if item["reason"] == "first_party_existing_game_reward_verified"
        ),
        "items": items,
    }


def load_verified_offer_urls(path):
    """Entries from data/verified_offer_urls.json; missing is empty, corrupt raises."""
    path = Path(path)
    if not path.exists():
        return []
    doc = json.loads(path.read_text(encoding="utf-8"))
    entries = doc.get("entries") if isinstance(doc, dict) else None
    if not isinstance(entries, list):
        raise ValueError("verified_offer_urls_invalid")
    return entries


def merge_verified_offer_urls(targets, entries):
    """Add gate-verified offer URLs to each target's known URLs (in memory only)."""
    by_game = {t.get("game"): t for t in targets}
    for e in entries:
        target = by_game.get(e.get("game")) if isinstance(e, dict) else None
        source, url = (e.get("source"), e.get("url")) if target is not None else (None, None)
        if not source or not url:
            continue
        known = target.setdefault("known_urls_by_source", {}).setdefault(source, [])
        if offer_identity_key(url, source) not in {offer_identity_key(u, source) for u in known}:
            known.append(url)
    return targets


_DIAG_CODE = re.compile(r"[a-z0-9_]{1,60}")


def _diag_code(value):
    """A short internal code; anything else (page text, URLs, titles) becomes "unrecognized"."""
    code = str(value or "").strip().lower()
    if not code:
        return "unknown"
    return code if _DIAG_CODE.fullmatch(code) else "unrecognized"


def source_diagnostics(review, detail_snapshots, fetch_cache):
    """Per-site counts for the Actions log: why details did not parse and why reviews happened.

    Added 2026-11-24 because the daily log only showed totals (e.g. Amefuri parse 0 for a month)
    and the private daily report is not readable from the log. Only internal codes and counts
    are printed - no URLs, titles, amounts or response text.
    """
    out = {}

    def bucket(sid):
        return out.setdefault(_diag_code(sid), {"fetchErrors": {}, "detailStates": {}, "reviewReasons": {}})

    def bump(counter, key):
        counter[key] = counter.get(key, 0) + 1

    for (sid, _url), value in (fetch_cache or {}).items():
        error = value[1] if isinstance(value, tuple) and len(value) == 2 else None
        if error is not None:
            code = summarize_fetch_error(error) if isinstance(error, BaseException) else _diag_code(error)
            bump(bucket(sid)["fetchErrors"], _diag_code(code))
    for item in detail_snapshots or []:
        if not isinstance(item, dict):
            continue
        e = item.get("sourceEvidence") or {}
        state = _diag_code(e.get("state"))
        if e.get("reason"):
            state = f"{state}:{_diag_code(e.get('reason'))}"
        bump(bucket(item.get("source"))["detailStates"], state[:80])
    for item in review or []:
        if not isinstance(item, dict):
            continue
        reason = _diag_code(item.get("reason"))
        if item.get("error"):
            reason = f"{reason}:{_diag_code(item.get('error'))}"
        bump(bucket(item.get("source"))["reviewReasons"], reason[:80])
    return dict(sorted(out.items()))


def main(after_scan=None):
    try:
        approvals = load_refresh_approvals()
    except (OSError, ValueError, TypeError):
        print("ERROR: approval registry is unreadable or invalid; no refresh performed", file=sys.stderr)
        return 2
    policy = load_json(POLICY)
    targets = load_json(TARGETS).get("games") or []
    try:
        merge_verified_offer_urls(
            targets, load_verified_offer_urls(Path(ROOT) / "data" / "verified_offer_urls.json"))
    except (OSError, ValueError, TypeError) as exc:
        # The remembered list only adds pages to recheck; without it the
        # refresh runs exactly as before.
        print(f"WARN: verified offer URL list unavailable: {type(exc).__name__}", file=sys.stderr)
    source_cfg = load_json(SOURCES)
    sources = {str(x.get("id") or ""): x for x in (source_cfg.get("sources") or [])}
    offerwall_domains = [
        str(x).lower().strip() for x in (source_cfg.get("offerwall_domains_discovered") or [])
        if str(x).strip()
    ]
    offerwall_presence_cfg = source_cfg.get("offerwall_presence_detection") or {}
    coverage_cfg = source_cfg.get("coverage_discovery") or {}
    policy_coverage_cfg = policy.get("coverageDiscovery") or {}
    coverage_enabled = (
        isinstance(coverage_cfg, dict)
        and coverage_cfg.get("enabled") is True
        and coverage_cfg.get("candidate_only") is True
        and coverage_cfg.get("never_publish") is True
        and isinstance(policy_coverage_cfg, dict)
        and policy_coverage_cfg.get("enabled") is True
        and policy_coverage_cfg.get("mode") == "candidate-only"
        and policy_coverage_cfg.get("requireFirstPartyVerificationBeforePublication") is True
        and policy_coverage_cfg.get("publishFromDiscovery") is False
    )
    coverage_sources = [
        x for x in (coverage_cfg.get("sources") or [])
        if isinstance(x, dict) and str(x.get("id") or "").strip()
    ]
    first_party_coverage_sources = [
        x for x in sources.values()
        if isinstance(x, dict)
        and x.get("discovery_only") is True
        and x.get("coverage_first_party_listing_enabled") is True
        and not device_only(x)
        and str(x.get("id") or "").strip()
    ]
    # Sources that are not discovery-only (MIKOSHI) may opt in explicitly. They go first so the
    # per-game lane limit below never drops them (2026-11-24: MIKOSHI lists 17 catalog games).
    first_party_coverage_sources = [
        x for x in sources.values()
        if isinstance(x, dict)
        and x.get("existing_game_listing_lane") is True
        and x.get("coverage_first_party_listing_enabled") is True
        and not device_only(x)
        and str(x.get("id") or "").strip()
        and x not in first_party_coverage_sources
    ] + first_party_coverage_sources
    new_game_discovery_sources = [
        x for x in sources.values()
        if isinstance(x, dict)
        and x.get("new_game_discovery_enabled") is True
        and not device_only(x)
        and str(x.get("id") or "").strip()
    ]
    try:
        offerwall_provider_registry_path = SOURCES.with_name("offerwall_providers.json")
        offerwall_provider_registry = load_offerwall_provider_registry(
            offerwall_provider_registry_path
        )
        offerwall_provider_label_registry = load_offerwall_provider_label_registry(
            offerwall_provider_registry_path, offerwall_provider_registry
        )
    except (OSError, ValueError, TypeError):
        # Provider enrichment is review-only metadata. If its registry is
        # malformed, omit enrichment rather than affecting publication logic.
        offerwall_provider_registry = {}
        offerwall_provider_label_registry = {}
    offerwall_presence_enabled = (
        isinstance(offerwall_presence_cfg, dict)
        and offerwall_presence_cfg.get("enabled") is True
        and offerwall_presence_cfg.get("follow_external_links") is False
        and offerwall_presence_cfg.get("persist") == "provider_domain_only"
        and offerwall_presence_cfg.get("require_target_context") is True
    )
    comparison_sources = [
        str(x).strip() for x in (policy.get("comparisonSources") or []) if str(x).strip()
    ]
    if not comparison_sources:
        print("ERROR: comparisonSources is empty", file=sys.stderr)
        return 2
    unknown = [x for x in comparison_sources if x not in sources]
    if unknown:
        print("ERROR: unregistered comparison sources: " + ", ".join(unknown), file=sys.stderr)
        return 2

    unified_daily_sources = [
        str(x).strip() for x in (policy.get("unifiedDailySources") or []) if str(x).strip()
    ]
    unified_sources_declared = "unifiedDailySources" in policy
    if unified_sources_declared and not unified_daily_sources:
        print("ERROR: unifiedDailySources is empty", file=sys.stderr)
        return 2
    if not unified_sources_declared:
        unified_daily_sources = list(comparison_sources)
    unknown_unified = [x for x in unified_daily_sources if x not in sources]
    if unknown_unified:
        print("ERROR: unregistered unified daily sources: " + ", ".join(unknown_unified), file=sys.stderr)
        return 2
    invalid_unified = [] if not unified_sources_declared else [
        x for x in unified_daily_sources
        if sources[x].get("new_game_discovery_enabled") is not True
    ]
    if invalid_unified:
        print("ERROR: unified source is not enabled for the shared discovery crawl: "
              + ", ".join(invalid_unified), file=sys.stderr)
        return 2

    original_published = PUBLISHED.read_bytes() if PUBLISHED.exists() else None
    previous_new_game_history = load_new_game_history(NEW_GAME_HISTORY)
    rows = read_published()
    original_row_count = len(rows)
    row_by_identity = {
        (
            str(r.get("game") or ""),
            str(r.get("site") or ""),
            offer_identity_key(r.get("url"), str(r.get("site") or "")),
        ): r
        for r in rows
        if r.get("url") and offer_identity_key(r.get("url"), str(r.get("site") or ""))
    }
    changed = 0  # reward changes are counted by stable offerKey after the gate
    review = []
    detail_snapshots = []
    strict_publication = (policy.get("structuredPublication") or {}).get("verifiedExistingGameGate") is True
    coverage_candidate_queue = []
    coverage_candidate_seen = set()
    new_game_candidate_queue = []
    new_game_candidate_seen = set()
    results = []
    checked_at = now_iso()
    refreshed = set()
    publication_changed = False
    fetch_cache = {}
    listing_session_openers = {}
    listing_session_bootstrap_requests = 0

    def fetch_once(url, source):
        nonlocal listing_session_bootstrap_requests
        if device_only(source):
            raise ValueError("device_only_source_cloud_fetch_disabled")
        key = (source.get("id"), exact_url_key(url))
        if key not in fetch_cache:
            try:
                if listing_session_required(url, source):
                    source_id = str(source.get("id") or "")
                    bootstrap = str(source.get("listing_session_bootstrap_url") or "").strip()
                    opener = listing_session_openers.get(source_id)
                    if opener is None:
                        opener = build_opener(
                            HTTPCookieProcessor(CookieJar()),
                            FirstPartyRedirectHandler(source),
                        )
                        # Establish the same anonymous first-party session that
                        # the category page uses before its jQuery AJAX request.
                        fetch_first_party(bootstrap, source, opener=opener)
                        listing_session_openers[source_id] = opener
                        listing_session_bootstrap_requests += 1
                    fetch_cache[key] = (
                        fetch_first_party(
                            url,
                            source,
                            opener=opener,
                            extra_headers={
                                "Referer": bootstrap,
                                "X-Requested-With": "XMLHttpRequest",
                                "Accept": "text/html, */*; q=0.01",
                            },
                        ),
                        None,
                    )
                else:
                    fetch_cache[key] = (fetch_first_party(url, source), None)
            except Exception as error:
                if isinstance(error, HTTPError):
                    # Cache the failure, not an open response. No error body is
                    # needed and no retry is authorized by its classification.
                    try:
                        error.close()
                    except OSError:
                        pass  # Preserve/cache the original HTTP failure.
                fetch_cache[key] = (None, error)
        result, error = fetch_cache[key]
        if error is not None:
            raise error
        return result

    listing_snapshots = {}
    listing_snapshot_reuses = 0

    def get_listing_snapshot(url, source, consumer):
        """Fetch one listing URL once and reuse the same snapshot across consumers."""
        nonlocal listing_snapshot_reuses
        key = (str(source.get("id") or ""), exact_url_key(url))
        if key in listing_snapshots:
            listing_snapshot_reuses += 1
            listing_snapshots[key]["consumers"].add(str(consumer or "unknown"))
            result = listing_snapshots[key]["result"]
            error = listing_snapshots[key]["error"]
            if error is not None:
                raise error
            return result

        try:
            result = fetch_once(url, source)
            error = None
        except Exception as exc:
            result = None
            error = exc
        listing_snapshots[key] = {
            "result": result,
            "error": error,
            "consumers": {str(consumer or "unknown")},
        }
        if error is not None:
            raise error
        return result

    def cached_listing_urls_for_source(source, consumer=None):
        source_id = str(source.get("id") or "")
        return [
            url for (sid, url), snapshot in listing_snapshots.items()
            if sid == source_id
            and snapshot.get("result") is not None
            and (
                consumer is None
                or str(consumer) in snapshot.get("consumers", set())
            )
        ]

    new_game_discovery_summary = {
        "sources": 0, "listingPages": 0, "fetchErrors": 0, "candidateCount": 0,
        "completeSources": 0, "incompleteSources": 0, "sourceResults": [],
    }
    for discovery_source in new_game_discovery_sources[:12]:
        new_game_discovery_summary["sources"] += 1
        source_error_start = new_game_discovery_summary["fetchErrors"]
        source_candidate_start = new_game_discovery_summary["candidateCount"]
        listing_limit = max(
            0, min(
                int(discovery_source.get("new_game_discovery_listing_limit")
                    or discovery_source.get("direct_listing_limit") or 0),
                100,
            )
        )
        explicit_listing_urls = [
            str(x).strip() for x in (discovery_source.get("direct_listing_urls") or [])
            if str(x).strip()
        ][:listing_limit]
        page_template = discovery_source.get("new_game_discovery_page_url_template")
        page_cap = max(1, min(int(discovery_source.get("new_game_discovery_max_pages") or 60), 100))
        use_pagination = (
            isinstance(page_template, str)
            and ("{page}" in page_template or "{start}" in page_template)
        )
        listing_urls = explicit_listing_urls
        # Each (url, group) pair belongs to one paginated listing; an empty or
        # repeated page ends only its own group so extra corners are still read.
        listing_groups = {}
        if use_pagination:
            extra_templates = [
                t for t in (discovery_source.get("new_game_discovery_extra_page_url_templates") or [])
                if isinstance(t, str)
            ][:8]
            listing_urls = []
            for group, template in enumerate([page_template] + extra_templates):
                for page in range(1, page_cap + 1):
                    url = paginated_listing_url(discovery_source, page, template)
                    if url:
                        listing_urls.append(url)
                        listing_groups[url] = group
        skipped_groups = set()
        aborted_groups = set()
        visited_groups = set()
        group_fetch_errors = {}
        multiple_groups = len(set(listing_groups.values())) > 1

        per_source_limit = max(
            1, min(int(discovery_source.get("new_game_discovery_candidate_limit") or 500), 5000)
        )
        remaining = per_source_limit
        seen_page_signatures = set()
        source_complete = not use_pagination
        pages_attempted = 0
        content_guard_failed = False
        min_first_page_identities = max(
            0, min(
                int(discovery_source.get("new_game_discovery_min_detail_identities_first_page") or 0),
                100,
            )
        )

        for listing_url in listing_urls:
            if remaining <= 0:
                break
            group = listing_groups.get(listing_url)
            if group in skipped_groups or group in aborted_groups:
                continue
            first_group_page = group not in visited_groups
            visited_groups.add(group)
            pages_attempted += 1
            new_game_discovery_summary["listingPages"] += 1
            if not source_host_allowed(listing_url, discovery_source):
                new_game_discovery_summary["fetchErrors"] += 1
                continue
            try:
                raw, final_url = get_listing_snapshot(listing_url, discovery_source, "new_game_discovery")
                signature = listing_detail_identity_signature(
                    raw, final_url, discovery_source, limit=5000
                )
                if (
                    pages_attempted == 1
                    and min_first_page_identities > 0
                    and len(signature) < min_first_page_identities
                ):
                    content_guard_failed = True
                    new_game_discovery_summary["fetchErrors"] += 1
                    break
                if use_pagination:
                    group_fetch_errors[group] = 0
                    if not signature or signature in seen_page_signatures:
                        # An extra corner that is empty (or echoes another
                        # listing) on page 1 is a failed read, not exhaustion.
                        if first_group_page and group:
                            content_guard_failed = True
                        skipped_groups.add(group)
                        if len(skipped_groups) >= len(set(listing_groups.values())):
                            source_complete = True
                        continue
                    seen_page_signatures.add(signature)
                runtime_source = dict(discovery_source)
                runtime_source["full_catalog_discovery_enabled"] = (
                    discovery_source.get("full_catalog_discovery_enabled") is True
                    or (use_pagination and source_complete)
                )
                candidates = discover_new_game_listing_candidates(
                    raw, final_url, runtime_source, targets, limit=remaining
                )
            except Exception:
                new_game_discovery_summary["fetchErrors"] += 1
                if multiple_groups:
                    group_fetch_errors[group] = group_fetch_errors.get(group, 0) + 1
                    if group_fetch_errors[group] >= 3:
                        aborted_groups.add(group)
                continue

            for candidate in candidates:
                key = (
                    candidate.get("source"),
                    candidate.get("offerIdentity"),
                )
                if key in new_game_candidate_seen:
                    continue
                new_game_candidate_seen.add(key)
                candidate["checkedAt"] = checked_at
                candidate.update(classify_new_game_candidate(candidate))
                new_game_candidate_queue.append(candidate)
                new_game_discovery_summary["candidateCount"] += 1
                remaining -= 1
                if remaining <= 0:
                    break

        candidate_limit_reached = remaining <= 0
        source_errors = new_game_discovery_summary["fetchErrors"] - source_error_start
        source_incomplete = (
            source_errors > 0
            or content_guard_failed
            or candidate_limit_reached
            or (use_pagination and not source_complete)
        )
        if source_incomplete:
            new_game_discovery_summary["incompleteSources"] += 1
        else:
            new_game_discovery_summary["completeSources"] += 1

        source_candidates = new_game_discovery_summary["candidateCount"] - source_candidate_start
        catalog_complete = (
            source_errors == 0
            and not candidate_limit_reached
            and not content_guard_failed
            and (
                discovery_source.get("full_catalog_discovery_enabled") is True
                or (use_pagination and source_complete)
            )
        )
        scan_complete = (
            source_errors == 0
            and not content_guard_failed
            and not candidate_limit_reached
            and (not use_pagination or source_complete)
        )
        new_game_discovery_summary["sourceResults"].append({
            "source": str(discovery_source.get("id") or ""),
            "sourceLabel": str(discovery_source.get("name") or discovery_source.get("id") or ""),
            "scope": str(
                discovery_source.get("new_game_discovery_scope")
                or discovery_source.get("coverage_scope")
                or "unspecified"
            ),
            "rankingRequired": source_participates_in_new_game_ranking(discovery_source),
            "listingPagesAttempted": pages_attempted,
            "fetchErrors": source_errors,
            "candidateCount": source_candidates,
            "scanComplete": scan_complete,
            "catalogComplete": catalog_complete,
            "candidateLimitReached": candidate_limit_reached,
            "contentGuardFailed": content_guard_failed,
        })

    for target in targets:
        game = str(target.get("game") or "").strip()
        game_policy = (policy.get("games") or {}).get(game) or {}
        if game_policy.get("enabled") is not True:
            continue
        aliases = [game] + [str(x) for x in (target.get("aliases") or []) if str(x).strip()]
        supplemental = [
            str(x).strip() for x in (game_policy.get("supplementalSources") or []) if str(x).strip()
        ]
        published_sources = [str(r.get("site") or "") for r in rows
                             if r.get("game") == game and r.get("site")]
        requested = list(dict.fromkeys(unified_daily_sources + comparison_sources + supplemental + published_sources))
        game_result = {"game": game, "sources": [], "standardConfirmed": 0}

        for source_id in requested:
            if source_id not in sources:
                review.append({
                    "game": game, "source": source_id, "reason": "unregistered_source",
                    "checkedAt": checked_at
                })
                continue
            source = sources[source_id]
            is_standard = source_id in unified_daily_sources
            if device_only(source):
                game_result["sources"].append({
                    "source": source_id, "standard": is_standard, "state": "device_only",
                    "knownOrDiscoveredUrls": 0, "confirmedOffers": 0,
                    "updatedRows": 0, "reviewRequired": 0,
                })
                continue
            current_rows = [
                r for r in rows
                if str(r.get("game") or "") == game and str(r.get("site") or "") == source_id
            ]
            reuse_unified_listing = (
                unified_sources_declared
                and source_id in unified_daily_sources
                and source.get("new_game_discovery_enabled") is True
            )
            if (source.get("scheduled_fetch_enabled", True) is not True
                    and not reuse_unified_listing):
                review.append({
                    "game": game,
                    "source": source_id,
                    "reason": "scheduled_source_fetch_disabled",
                    "existingRows": len(current_rows),
                    "checkedAt": checked_at,
                })
                game_result["sources"].append({
                    "source": source_id,
                    "standard": is_standard,
                    "knownOrDiscoveredUrls": 0,
                    "confirmedOffers": 0,
                    "updatedRows": 0,
                    "reviewRequired": 1,
                    "state": "review_required",
                })
                continue
            urls = []
            known_detail_fetch_enabled = source.get("scheduled_known_detail_fetch_enabled", True) is True
            if known_detail_fetch_enabled:
                for u in ((target.get("known_urls_by_source") or {}).get(source_id) or []):
                    if source_host_allowed(u, source):
                        urls.append(u)
                for r in current_rows:
                    u = str(r.get("url") or "")
                    if u and source_host_allowed(u, source):
                        urls.append(u)

            listing_errors = []
            discovered = []
            offerwall_presence = []
            listing_limit = max(0, min(2, int(source.get("direct_listing_limit", 2))))
            detail_limit = max(0, min(6, int(source.get("direct_detail_limit", 6))))
            if reuse_unified_listing:
                detail_limit = max(
                    detail_limit,
                    max(0, min(6, int(source.get("coverage_detail_review_limit_per_game") or 0))),
                )
            cached_discovery_listing_urls = cached_listing_urls_for_source(
                source, consumer="new_game_discovery"
            )
            existing_listing_urls = (
                cached_discovery_listing_urls
                if cached_discovery_listing_urls
                else target_listing_urls(source, aliases)[:listing_limit]
            )
            for listing_url in existing_listing_urls:
                try:
                    raw, final_url = get_listing_snapshot(listing_url, source, "existing_game_refresh")
                    if target_present(visible_text(raw), aliases):
                        discovered.extend(discover_detail_links(raw, final_url, source, aliases, limit=6))
                        if offerwall_presence_enabled:
                            offerwall_presence.extend(
                                discover_offerwall_presence(raw, final_url, aliases, offerwall_domains, limit=6)
                            )
                except Exception as e:
                    listing_errors.append({"url": listing_url, "error": summarize_fetch_error(e)})
            urls.extend(discovered)
            offerwall_presence = list(dict.fromkeys(offerwall_presence))
            offerwall_candidates = offerwall_provider_candidates(
                offerwall_presence, offerwall_provider_registry
            )
            deduped_urls = []
            seen_identities = set()
            for candidate_url in urls:
                exact = exact_url_key(candidate_url)
                identity = offer_identity_key(exact, source_id)
                if not exact or not identity or identity in seen_identities:
                    continue
                seen_identities.add(identity)
                deduped_urls.append(exact)
            # The discovery budget must not truncate already published offers.
            published_identities = {
                offer_identity_key(r.get("url"), source_id) for r in current_rows
            } if known_detail_fetch_enabled else set()
            published_urls = [u for u in deduped_urls
                              if offer_identity_key(u, source_id) in published_identities]
            discovery_urls = [u for u in deduped_urls
                              if offer_identity_key(u, source_id) not in published_identities]
            if unified_sources_declared and source_id in unified_daily_sources:
                for observed_url in discovery_urls:
                    review.append({
                        "game": game,
                        "source": source_id,
                        "url": observed_url,
                        "reason": "first_party_existing_game_listing_offer_observed",
                        "candidateOnly": True,
                        "publicationAuthorized": False,
                        "checkedAt": checked_at,
                    })
            discovery_budget = max(0, detail_limit - len(published_urls))
            urls = published_urls + discovery_urls[:discovery_budget]

            source_result = {
                "source": source_id,
                "standard": is_standard,
                "knownOrDiscoveredUrls": len(urls),
                "offerwallPresenceDomains": len(offerwall_presence),
                "offerwallReviewedProviders": len(offerwall_candidates),
                "confirmedOffers": 0,
                "updatedRows": 0,
                "reviewRequired": 0,
            }
            if len(discovery_urls) > discovery_budget:
                review.append({
                    "game": game, "source": source_id, "reason": "detail_limit_reached",
                    "deferredCount": len(discovery_urls) - discovery_budget,
                    "checkedAt": checked_at,
                })
                source_result["reviewRequired"] += 1

            if not urls:
                if offerwall_presence:
                    review.append({
                        "game": game,
                        "source": source_id,
                        "reason": "offerwall_presence_candidate",
                        "providerDomains": offerwall_presence,
                        "providerCandidates": offerwall_candidates,
                        "listingErrors": [item["error"] for item in listing_errors],
                        "checkedAt": checked_at,
                    })
                else:
                    review.append({
                        "game": game, "source": source_id, "reason": "discovery_required",
                        "listingErrors": [item["error"] for item in listing_errors],
                        "knownDetailFetchEnabled": known_detail_fetch_enabled,
                        "checkedAt": checked_at
                    })
                source_result["reviewRequired"] += 1
                source_result["state"] = "review_required"
                game_result["sources"].append(source_result)
                continue

            if offerwall_presence:
                review.append({
                    "game": game,
                    "source": source_id,
                    "reason": "offerwall_presence_candidate",
                    "providerDomains": offerwall_presence,
                    "listingErrors": [item["error"] for item in listing_errors],
                    "checkedAt": checked_at,
                })
                source_result["reviewRequired"] += 1

            # Existing detail URLs do not imply the discovery listing worked.
            # Preserve each failure while still inspecting known offers.
            for listing_error in listing_errors:
                review.append({
                    "game": game, "source": source_id, "url": listing_error["url"],
                    "reason": "listing_fetch_failed", "error": listing_error["error"],
                    "checkedAt": checked_at,
                })
                source_result["reviewRequired"] += 1

            for url in urls:
                try:
                    detail = inspect_detail(
                        url, source, aliases, fetcher=fetch_once,
                        provider_label_registry=offerwall_provider_label_registry,
                    )
                except Exception as e:
                    review.append({
                        "game": game, "source": source_id, "url": url,
                        "reason": "fetch_failed", "error": summarize_fetch_error(e), "checkedAt": checked_at
                    })
                    source_result["reviewRequired"] += 1
                    continue

                evidence = detail.get("sourceEvidence")
                if evidence is not None:
                    detail_snapshots.append({
                        "origin": "current_first_party_detail", "game": game,
                        "source": source_id, "requestedUrl": url, "url": detail["url"],
                        "sourceEvidence": evidence, "checkedAt": checked_at,
                    })
                    if evidence.get("state") == "parsed" and evidence.get("downstreamTermsRequired") is True:
                        provider_candidates = offerwall_provider_candidates_from_text(
                            evidence.get("termsText", ""), offerwall_provider_label_registry
                        )
                        if provider_candidates:
                            evidence = dict(evidence)
                            evidence["downstreamProviderCandidates"] = provider_candidates
                    existing = row_by_identity.get((game, source_id, offer_identity_key(url, source_id)))
                    item = {"game": game, "source": source_id, "url": detail["url"],
                            "reason": "structured_offer_review_required" if evidence["state"] == "parsed"
                            else evidence.get("reason", "source_structure_review_required"),
                            "sourceEvidence": evidence, "checkedAt": checked_at}
                    if (
                        existing is None
                        and source_id == "coincome"
                        and evidence.get("state") == "parsed"
                        and evidence.get("parserVersion") == "coincome-detail-review-v2"
                        and type(evidence.get("displayedRewardYen")) is int
                        and evidence.get("displayedRewardYen") > 0
                    ):
                        item.update({
                            "reason": "first_party_existing_game_new_offer_candidate",
                            "detectedReward": evidence["displayedRewardYen"],
                            "platformHint": evidence.get("platform") or "",
                            "candidateOnly": True,
                            "firstPartyVerificationRequired": True,
                            "autoCreateAuthorized": False,
                            "publicationAuthorized": False,
                        })
                    if existing is not None:
                        item["storedPlatform"] = existing.get("platform") or ""
                        item["storedReward"] = existing.get("reward") or ""
                        if evidence["state"] == "parsed":
                            item["platformMatches"] = evidence["platform"] == existing.get("platform")
                            item["requiredChecks"] = ["reward_unit_conversion", "complete_terms_vs_published_row"]
                            if source_id == "moppy":
                                displayed = evidence.get("displayedRewardPoints")
                                try:
                                    stored = int(str(existing.get("reward") or "").replace(",", ""))
                                except (TypeError, ValueError):
                                    stored = None
                                item["shellDisplayedReward"] = displayed
                                item["shellRewardMatchesStored"] = (
                                    type(displayed) is int and stored is not None and displayed == stored
                                )
                                if type(displayed) is int and stored is not None and displayed != stored:
                                    item["reason"] = "moppy_shell_reward_change_candidate"
                                    item["detectedReward"] = displayed
                                    item["candidateOnly"] = True
                                    item["publicationAuthorized"] = False
                                    item["requiredChecks"] = [
                                        "point_get_destination_reward",
                                        "complete_terms_vs_published_row",
                                    ]
                            if after_scan is not None and strict_publication:
                                reason = "verified_publication_gate_pending"
                            elif source_id == "warau":
                                reason = approved_refresh_reason(existing, evidence,
                                    approvals.get(existing.get("offerKey")), checked_at)
                            elif source_id == "moppy":
                                # Publication is owned by the strict daily gate,
                                # never by a shell/current-points shortcut.
                                reason = "verified_publication_gate_required"
                            else:
                                reason = "source_refresh_not_enabled"
                            identity_rows = [r for r in current_rows
                                if offer_identity_key(r.get("url"), source_id) == offer_identity_key(url, source_id)]
                            if len(identity_rows) != 1 or sum(r.get("offerKey") == existing.get("offerKey") for r in rows) != 1:
                                reason = "ambiguous_published_identity"
                            if reason is None:
                                check_date = datetime.fromisoformat(checked_at).astimezone(
                                    timezone(timedelta(hours=9))).date().isoformat()
                                if existing.get("updatedAt") != check_date:
                                    existing["updatedAt"] = check_date
                                    publication_changed = True
                                refreshed.add(existing["offerKey"])
                                source_result["confirmedOffers"] += 1
                                source_result["updatedRows"] += 1
                                continue
                            item["approvalHoldReason"] = reason
                    review.append(item)
                    source_result["reviewRequired"] += 1
                    continue

                if not detail["targetPresent"]:
                    review.append({
                        "game": game, "source": source_id, "url": detail["url"],
                        "reason": "target_not_confirmed", "checkedAt": checked_at
                    })
                    source_result["reviewRequired"] += 1
                    continue

                key = (game, source_id, offer_identity_key(url, source_id))
                existing = row_by_identity.get(key)
                if source.get("generic_reward_detection_enabled", True) is not True:
                    item = {
                        "game": game,
                        "source": source_id,
                        "url": detail["url"],
                        "reason": "source_specific_reward_parser_required",
                        "platformHint": detail.get("platform") or "",
                        "checkedAt": checked_at,
                    }
                    if existing is not None:
                        item["storedReward"] = existing.get("reward") or ""
                        item["storedPlatform"] = existing.get("platform") or ""
                    review.append(item)
                    source_result["reviewRequired"] += 1
                    continue

                if existing is None:
                    review.append({
                        "game": game, "source": source_id, "url": detail["url"],
                        "reason": "unpublished_offer_found",
                        "detectedStrongRewards": detail.get("strongCandidates") or [],
                        "detectedWeakRewards": detail.get("weakCandidates") or [],
                        "platformHint": detail["platform"],
                        "checkedAt": checked_at
                    })
                    source_result["reviewRequired"] += 1
                    continue

                try:
                    old_reward = int(float(existing.get("reward") or 0))
                except Exception:
                    old_reward = 0
                detected, reward_method, strong, weak, generic = choose_existing_reward(
                    detail.get("_text") or "", old_reward
                )

                if detected is not None and detected == old_reward:
                    # A page-wide numeric match is discovery evidence only.
                    # It does not bind the amount/unit, OS and complete terms to
                    # this offer. Keep all published fields unchanged until a
                    # source-specific verifier can establish that binding.
                    review.append({
                        "game": game, "source": source_id, "url": detail["url"],
                        "reason": "offer_terms_review_required",
                        "storedReward": old_reward,
                        "detectedReward": detected,
                        "rewardMethod": reward_method,
                        "storedPlatform": existing.get("platform") or "",
                        "platformHint": detail.get("platform") or "",
                        "requiredChecks": [
                            "offer_identity", "reward_unit", "platform",
                            "achievement_conditions", "deadline", "availability",
                        ],
                        "checkedAt": checked_at,
                    })
                    source_result["reviewRequired"] += 1
                elif detected is not None and detected != old_reward:
                    review.append({
                        "game": game, "source": source_id, "url": detail["url"],
                        "reason": "reward_change_candidate",
                        "storedReward": old_reward,
                        "detectedReward": detected,
                        "rewardMethod": reward_method,
                        "checkedAt": checked_at
                    })
                    source_result["reviewRequired"] += 1
                else:
                    review.append({
                        "game": game, "source": source_id, "url": detail["url"],
                        "reason": "reward_review_required",
                        "rewardMethod": reward_method,
                        "storedReward": old_reward,
                        "strongCandidates": strong,
                        "weakCandidates": weak,
                        "genericCandidates": generic[-12:],
                        "checkedAt": checked_at
                    })
                    source_result["reviewRequired"] += 1

            if source_result["updatedRows"] > 0:
                source_result["state"] = "confirmed"
                if is_standard:
                    game_result["standardConfirmed"] += 1
            elif source_result["reviewRequired"] > 0:
                source_result["state"] = "review_required"
            else:
                source_result["state"] = "not_confirmed"
            game_result["sources"].append(source_result)

        coverage_summary = {
            "enabled": coverage_enabled,
            "candidateCount": 0,
            "gapCount": 0,
            "coveredCount": 0,
            "fetchErrors": 0,
            "detailReviewCount": 0,
            "verifiedRewardCandidateCount": 0,
        }
        if coverage_enabled:
            for discovery_source in coverage_sources[:3]:
                query_url = coverage_query_url(discovery_source, aliases)
                if not query_url:
                    coverage_summary["fetchErrors"] += 1
                    review.append({
                        "game": game,
                        "source": str(discovery_source.get("id") or ""),
                        "reason": "coverage_discovery_config_invalid",
                        "checkedAt": checked_at,
                    })
                    continue
                try:
                    raw, final_url = fetch_once(query_url, discovery_source)
                    max_candidates = int(discovery_source.get("max_candidates_per_game") or 24)
                    candidates = discover_coverage_candidates(
                        raw, aliases, discovery_source, limit=max_candidates
                    )
                except Exception as error:
                    coverage_summary["fetchErrors"] += 1
                    review.append({
                        "game": game,
                        "source": str(discovery_source.get("id") or ""),
                        "url": query_url,
                        "reason": "coverage_discovery_fetch_failed",
                        "error": summarize_fetch_error(error),
                        "checkedAt": checked_at,
                    })
                    continue

                coverage_summary["candidateCount"] += len(candidates)
                for candidate in candidates:
                    if coverage_candidate_is_covered(candidate, rows, game):
                        coverage_summary["coveredCount"] += 1
                        continue
                    coverage_summary["gapCount"] += 1
                    discovery_source_id = str(discovery_source.get("id") or "")
                    queue_item = coverage_candidate_queue_item(
                        game, candidate, discovery_source_id, final_url, checked_at, sources
                    )
                    queue_key = coverage_candidate_key(game, candidate, discovery_source_id)
                    if queue_key not in coverage_candidate_seen:
                        coverage_candidate_seen.add(queue_key)
                        coverage_candidate_queue.append(queue_item)
                    review.append({
                        **queue_item,
                        "reason": "external_coverage_gap_candidate",
                    })

            for discovery_source in first_party_coverage_sources[:7]:
                detail_review_enabled = discovery_source.get("coverage_detail_review_enabled") is True
                detail_review_remaining = max(
                    0, min(
                        int(discovery_source.get("coverage_detail_review_limit_per_game") or 0),
                        8,
                    )
                )
                configured_listing_urls = [
                    str(x).strip() for x in (discovery_source.get("direct_listing_urls") or [])
                    if str(x).strip()
                ]
                paginated_discovery = (
                    isinstance(discovery_source.get("new_game_discovery_page_url_template"), str)
                    and "{page}" in discovery_source.get("new_game_discovery_page_url_template", "")
                )
                if (
                    discovery_source.get("full_catalog_discovery_enabled") is True
                    or paginated_discovery
                ):
                    listing_urls = cached_listing_urls_for_source(
                        discovery_source, consumer="new_game_discovery"
                    )
                    if not listing_urls and discovery_source.get("full_catalog_discovery_enabled") is True:
                        listing_urls = configured_listing_urls[
                            :max(0, min(100, int(discovery_source.get("direct_listing_limit", 1))))
                        ]
                    elif not listing_urls:
                        listing_urls = configured_listing_urls[
                            :max(0, min(2, int(discovery_source.get("direct_listing_limit", 1))))
                        ]
                else:
                    listing_urls = configured_listing_urls[
                        :max(0, min(2, int(discovery_source.get("direct_listing_limit", 1))))
                    ]
                for listing_url in listing_urls:
                    if not source_host_allowed(listing_url, discovery_source):
                        coverage_summary["fetchErrors"] += 1
                        review.append({
                            "game": game,
                            "source": str(discovery_source.get("id") or ""),
                            "url": listing_url,
                            "reason": "first_party_coverage_config_invalid",
                            "checkedAt": checked_at,
                        })
                        continue
                    try:
                        raw, final_url = get_listing_snapshot(listing_url, discovery_source, "known_game_coverage")
                        candidates = discover_first_party_listing_candidates(
                            raw, final_url, discovery_source, aliases,
                            limit=max(1, min(8, int(discovery_source.get("coverage_candidate_limit") or 4))),
                        )
                    except Exception as error:
                        coverage_summary["fetchErrors"] += 1
                        review.append({
                            "game": game,
                            "source": str(discovery_source.get("id") or ""),
                            "url": listing_url,
                            "reason": "first_party_coverage_fetch_failed",
                            "error": summarize_fetch_error(error),
                            "checkedAt": checked_at,
                        })
                        continue

                    coverage_summary["candidateCount"] += len(candidates)
                    for candidate in candidates:
                        if detail_review_enabled and detail_review_remaining > 0:
                            candidate_url = str(candidate.get("firstPartyCandidateUrl") or "").strip()
                            if candidate_url and source_host_allowed(candidate_url, discovery_source):
                                detail_review_remaining -= 1
                                try:
                                    detail = inspect_detail(
                                        candidate_url,
                                        discovery_source,
                                        aliases,
                                        fetcher=fetch_once,
                                        provider_label_registry=offerwall_provider_label_registry,
                                    )
                                    evidence = detail.get("sourceEvidence")
                                    if isinstance(evidence, dict):
                                        detail_snapshots.append({
                                            "origin": "current_first_party_detail", "game": game,
                                            "source": discovery_source["id"], "requestedUrl": candidate_url,
                                            "url": detail.get("url") or candidate_url,
                                            "sourceEvidence": evidence, "checkedAt": checked_at,
                                        })
                                    coverage_summary["detailReviewCount"] += 1
                                    if (
                                        isinstance(evidence, dict)
                                        and evidence.get("state") == "parsed"
                                        and type(evidence.get("verifiedCurrentRewardYen")) is int
                                    ):
                                        coverage_summary["verifiedRewardCandidateCount"] += 1
                                        source_id = str(discovery_source.get("id") or "")
                                        detected_reward = evidence["verifiedCurrentRewardYen"]
                                        identity = offer_identity_key(candidate_url, source_id)
                                        existing = row_by_identity.get((game, source_id, identity))
                                        reason = "first_party_existing_game_new_offer_candidate"
                                        stored_reward = None
                                        reward_matches_stored = None
                                        if existing is not None:
                                            try:
                                                stored_reward = int(str(existing.get("reward") or "").replace(",", ""))
                                            except (TypeError, ValueError):
                                                stored_reward = None
                                            if stored_reward is not None:
                                                reward_matches_stored = detected_reward == stored_reward
                                                reason = (
                                                    "first_party_existing_game_reward_verified"
                                                    if reward_matches_stored
                                                    else "first_party_existing_game_reward_change_candidate"
                                                )
                                        item = {
                                            "game": game,
                                            "source": source_id,
                                            "url": detail.get("url") or candidate_url,
                                            "reason": reason,
                                            "detectedReward": detected_reward,
                                            "platformHint": evidence.get("platform") or "",
                                            "sourceEvidence": evidence,
                                            "candidateOnly": True,
                                            "firstPartyVerificationRequired": True,
                                            "autoCreateAuthorized": False,
                                            "publicationAuthorized": False,
                                            "checkedAt": checked_at,
                                        }
                                        if stored_reward is not None:
                                            item["storedReward"] = stored_reward
                                            item["rewardMatchesStored"] = reward_matches_stored
                                        review.append(item)
                                    else:
                                        review.append({
                                            "game": game,
                                            "source": str(discovery_source.get("id") or ""),
                                            "url": detail.get("url") or candidate_url,
                                            "reason": "first_party_existing_game_detail_review_required",
                                            "sourceEvidence": evidence or {},
                                            "candidateOnly": True,
                                            "publicationAuthorized": False,
                                            "checkedAt": checked_at,
                                        })
                                except Exception as error:
                                    coverage_summary["fetchErrors"] += 1
                                    review.append({
                                        "game": game,
                                        "source": str(discovery_source.get("id") or ""),
                                        "url": candidate_url,
                                        "reason": "first_party_existing_game_detail_fetch_failed",
                                        "error": summarize_fetch_error(error),
                                        "candidateOnly": True,
                                        "publicationAuthorized": False,
                                        "checkedAt": checked_at,
                                    })

                        if coverage_candidate_is_covered(candidate, rows, game):
                            coverage_summary["coveredCount"] += 1
                            continue
                        coverage_summary["gapCount"] += 1
                        discovery_source_id = str(discovery_source.get("id") or "")
                        queue_item = coverage_candidate_queue_item(
                            game, candidate, discovery_source_id, final_url, checked_at, sources
                        )
                        queue_key = coverage_candidate_key(game, candidate, discovery_source_id)
                        if queue_key not in coverage_candidate_seen:
                            coverage_candidate_seen.add(queue_key)
                            coverage_candidate_queue.append(queue_item)
                        review.append({
                            **queue_item,
                            "reason": "first_party_coverage_gap_candidate",
                        })
        game_result["coverageDiscovery"] = coverage_summary

        game_result["standardTotal"] = len(unified_daily_sources)
        game_result["comparisonReady"] = (
            game_result["standardConfirmed"] >= int(policy.get("minimumConfirmedSourcesForComparison") or 2)
        )
        results.append(game_result)

    # Consume the same in-memory snapshots before they are released. The hook
    # is optional, cannot silently fail, and runs before any publication write.
    hook_result = {}
    if after_scan is not None:
        before_hook = [dict(row) for row in rows]
        hook_result = after_scan(items=new_game_candidate_queue, sources=sources, targets=targets,
                   rows=rows, checked_at=checked_at, fetcher=fetch_once,
                   review_items=review, publication_policy=policy.get("structuredPublication", {}),
                   detail_snapshots=detail_snapshots) or {}
        publication_changed = publication_changed or before_hook != rows
        old_rewards = {row.get("offerKey"): row.get("reward") for row in before_hook}
        changed = sum(row.get("offerKey") in old_rewards and old_rewards[row["offerKey"]] != row.get("reward") for row in rows)
        confirmed_keys = set(hook_result.get("confirmedOfferKeys", []))
        refreshed.update(confirmed_keys)
        for game_result in results:
            for source_result in game_result["sources"]:
                confirmed = sum(row.get("offerKey") in confirmed_keys for row in rows
                    if row.get("game") == game_result["game"] and row.get("site") == source_result["source"])
                if confirmed:
                    source_result["confirmedOffers"] = max(source_result["confirmedOffers"], confirmed)
                    source_decisions = [d for d in hook_result.get("publicationDecisions", [])
                                        if d.get("game") == game_result["game"] and d.get("source") == source_result["source"]]
                    source_result["publicationEligible"] = confirmed
                    source_result["updatedRows"] = sum(d.get("updated") is True and not d.get("added") for d in source_decisions)
                    source_result["addedRows"] = sum(d.get("added") is True for d in source_decisions)
                    source_result["state"] = "confirmed"
            game_result["standardConfirmed"] = sum(s.get("standard") is True and s["state"] == "confirmed"
                                                     for s in game_result["sources"])
            game_result["comparisonReady"] = game_result["standardConfirmed"] >= int(policy.get("minimumConfirmedSourcesForComparison") or 2)

    if publication_changed:
        if not PUBLISHED.exists() or PUBLISHED.read_bytes() != original_published:
            print("ERROR: published data changed during refresh; refusing to overwrite", file=sys.stderr)
            return 2
        write_published(rows)

    STATUS.parent.mkdir(parents=True, exist_ok=True)
    status = {
        "phase": "DIRECT_COMPARISON_REFRESH_V1",
        "checkedAt": checked_at,
        "coverageDiscoveryVersion": 2,
        "coverageDiscoveryMode": "candidate-only" if coverage_enabled else "disabled",
        "comparisonSources": comparison_sources,
        "unifiedDailySources": unified_daily_sources,
        "apiCalls": 0,
        "publishedRewardChanges": changed,
        "publishedRowsBefore": original_row_count,
        "publishedRowsAfter": len(rows),
        "sourceHealth": source_health(sources, fetch_cache, detail_snapshots,
                                      hook_result.get("publicationDecisions", []), new_game_candidate_queue),
        "refreshedRows": len(refreshed),
        "reviewCount": len(review),
        "existingRewardChangeCandidateCount": sum(
            1 for item in review
            if str(item.get("reason") or "") in {
                "reward_change_candidate",
                "moppy_shell_reward_change_candidate",
                "first_party_existing_game_reward_change_candidate",
            }
        ),
        "existingGameNewOfferCandidateCount": sum(
            1 for item in review
            if str(item.get("reason") or "") == "first_party_existing_game_new_offer_candidate"
        ),
        "existingGameVerifiedRewardCount": sum(
            1 for item in review
            if str(item.get("reason") or "") == "first_party_existing_game_reward_verified"
        ),
        "coverageCandidateQueueCount": len(coverage_candidate_queue),
        "newGameCandidateQueueCount": len(new_game_candidate_queue),
        "newGameDiscovery": new_game_discovery_summary,
        "listingSnapshot": {
            "mode": "fetch_once_reuse_many",
            "uniqueListings": len(listing_snapshots),
            "uniqueRequests": len(fetch_cache) + listing_session_bootstrap_requests,
            "sessionBootstrapRequests": listing_session_bootstrap_requests,
            "failedRequests": sum(error is not None for _, error in fetch_cache.values()),
            "reuseCount": listing_snapshot_reuses,
            "consumers": sorted({
                consumer
                for snapshot in listing_snapshots.values()
                for consumer in snapshot.get("consumers", set())
            }),
        },
        "games": results,
        "success": True,
    }
    tmp = STATUS.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATUS)

    compatibility_results = []
    for game_result in results:
        ready = bool(game_result.get("comparisonReady"))
        refreshed = sum(
            int(x.get("updatedRows") or 0)
            for x in (game_result.get("sources") or [])
            if x.get("standard") is True
        )
        compatibility_results.append({
            "game": game_result.get("game"),
            "returncode": 0,
            "publishableCount": refreshed,
            "collectionComplete": ready,
            "degradedReasons": [] if ready else ["comparison_sources_below_minimum"],
            "standardConfirmed": game_result.get("standardConfirmed", 0),
            "standardTotal": game_result.get("standardTotal", 0),
        })

    compatibility = {
        "phase": "DIRECT_COMPARISON_REFRESH_V1",
        "startedAt": checked_at,
        "finishedAt": checked_at,
        "enabledGames": [x.get("game") for x in results],
        "results": compatibility_results,
        "success": True,
    }
    tmp_legacy = LEGACY_STATUS.with_suffix(".json.tmp")
    tmp_legacy.write_text(json.dumps(compatibility, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_legacy.replace(LEGACY_STATUS)

    review_payload = {
        "phase": "DIRECT_COMPARISON_REVIEW_V1",
        "checkedAt": checked_at,
        "coverageDiscoveryVersion": 2,
        "items": review,
    }
    tmp2 = REVIEW.with_suffix(".json.tmp")
    tmp2.write_text(json.dumps(review_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp2.replace(REVIEW)

    candidate_path = REVIEW.with_name("comparison_candidate_queue.json")
    candidate_payload = {
        "phase": "DIRECT_COMPARISON_CANDIDATE_QUEUE_V1",
        "checkedAt": checked_at,
        "coverageDiscoveryVersion": 2,
        "candidateOnly": True,
        "firstPartyVerificationRequired": True,
        "publicationAuthorized": False,
        "count": len(coverage_candidate_queue),
        "items": coverage_candidate_queue,
    }
    tmp3 = candidate_path.with_suffix(".json.tmp")
    tmp3.write_text(json.dumps(candidate_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp3.replace(candidate_path)

    new_game_clusters = build_new_game_candidate_clusters(new_game_candidate_queue)
    new_game_review_priority = build_new_game_review_priority(
        new_game_candidate_queue, new_game_clusters
    )
    new_game_history = build_new_game_history(
        new_game_candidate_queue, previous_new_game_history, checked_at
    )
    new_today_keys = {
        key for key, item in new_game_history["items"].items()
        if item.get("active") is True and item.get("isNewToday") is True
    }
    for item in new_game_candidate_queue:
        item["firstSeen"] = (
            new_game_history["items"].get(new_game_history_key(item), {}).get("firstSeen")
        )
        item["isNewToday"] = new_game_history_key(item) in new_today_keys

    new_game_payload = {
        "phase": "DIRECT_NEW_GAME_CANDIDATE_QUEUE_V1",
        "checkedAt": checked_at,
        "candidateOnly": True,
        "firstPartyVerificationRequired": True,
        "autoCreateAuthorized": False,
        "publicationAuthorized": False,
        "count": len(new_game_candidate_queue),
        "newTodayCount": len(new_today_keys),
        "likelyGameCount": sum(1 for x in new_game_candidate_queue if x.get("classification") == "likely_game"),
        "likelyNonGameCount": sum(1 for x in new_game_candidate_queue if x.get("classification") == "likely_non_game"),
        "reviewClassificationCount": sum(1 for x in new_game_candidate_queue if x.get("classification") == "review"),
        "clusterCount": len(new_game_clusters),
        "clusters": new_game_clusters,
        "reviewPriority": new_game_review_priority,
        "items": new_game_candidate_queue,
    }
    tmp4 = NEW_GAME_QUEUE.with_suffix(".json.tmp")
    tmp4.write_text(json.dumps(new_game_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp4.replace(NEW_GAME_QUEUE)

    tmp5 = NEW_GAME_HISTORY.with_suffix(".json.tmp")
    tmp5.write_text(json.dumps(new_game_history, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp5.replace(NEW_GAME_HISTORY)

    existing_game_payload = build_existing_game_candidate_queue(review, checked_at)
    tmp6 = EXISTING_GAME_QUEUE.with_suffix(".json.tmp")
    tmp6.write_text(
        json.dumps(existing_game_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    tmp6.replace(EXISTING_GAME_QUEUE)

    print("Direct comparison refresh complete")
    print("API calls: 0")
    print("Reward changes:", changed)
    print("Review items:", len(review))
    for health in status["sourceHealth"]:
        print(f"{health['source']}: fetch成功={health['fetchSuccess']} parse成功={health['parseSuccess']} "
              f"publication可能={health['publicationEligible']} candidate-only={health['candidateOnly']} "
              f"device-only={health['deviceOnly']} fetch失敗={health['fetchFailed']}")
    try:
        print("SOURCE_DIAGNOSTICS " + json.dumps(source_diagnostics(review, detail_snapshots, fetch_cache),
                                                 ensure_ascii=False, sort_keys=True))
    except Exception as error:  # diagnostics must never fail the refresh
        print(f"WARN: source diagnostics unavailable: {type(error).__name__}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
