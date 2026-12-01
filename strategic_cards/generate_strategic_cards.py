import json
import os
import re
import xml.etree.ElementTree as ET
from html import unescape
from datetime import datetime, timezone, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from selectolax.lexbor import LexborHTMLParser
try:
    from googlenewsdecoder import gnewsdecoder
except ImportError:
    gnewsdecoder = None
from google import genai
from google.genai import types

ROOT = Path(__file__).resolve().parent.parent
NEWS_FILE = ROOT / "news.json"
DATA_FILE = ROOT / "strategic_cards.json"
ARCHIVE_DIR = ROOT / "strategic_cards" / "archive"
TZ = ZoneInfo("Africa/Tunis")
MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
MAX_CANDIDATES = 60
MAX_CARD_AGE_DAYS = 7
MAX_ARCHIVE_CARDS_PER_TYPE = 300
MAX_CARDS_PER_RUN = max(1, int(os.getenv("MAX_CARDS_PER_RUN", "1")))

# Supplemental searches widen strategic coverage beyond the existing daily-news
# feed, especially for diplomacy, defense policy, logistics, and defense economics.
STRATEGIC_RSS_QUERIES = {
    "defense_economics": [
        '"defense economics" OR "defence economics" OR "critical minerals" OR "اقتصاد الدفاع" OR "المعادن الحيوية" Africa security',
        '"Morocco" ("defense industry" OR "defence industry" OR "defense industrial base" OR "صناعة الدفاع" OR "الصناعة الدفاعية" OR "صناعة السلاح")'
    ],
    "military_transformation": [
        '"military restructuring" OR "autonomous warfare" OR "military AI" OR "إعادة هيكلة الجيش" OR "الذكاء الاصطناعي العسكري"'
    ],
    "defense_strategy": [
        '"military mobility" OR "defense readiness" OR "military logistics" OR "الجاهزية الدفاعية" OR "النقل العسكري" Europe NATO'
    ],
    "regional_crisis": [
        '"diplomatic crisis" OR "sever diplomatic relations" OR "crise diplomatique" OR "قطع العلاقات الدبلوماسية" Algeria UAE Libya Sudan Sahel'
    ],
    "strategic_assessment": [
        '"geopolitical competition" OR "regional security" OR "national security strategy" OR "security strategy" OR "defense policy" OR "defence policy" OR "توازنات إقليمية" OR "الأمن الإقليمي" OR "استراتيجية الأمن القومي" OR "السياسة الدفاعية" Africa Sahel North Africa'
    ],
    # Broad source-specific monitoring list kept in code only. The public page
    # displays research cards, not this internal list of institutions.
    "source_iiss": ['site:iiss.org (Africa OR Sahel OR security OR military OR defence OR defense OR strategy OR geopolitics)'],
    "source_csis": ['site:csis.org (Africa OR Sahel OR security OR military OR defence OR defense OR strategy OR geopolitics)'],
    "source_chatham_house": ['site:chathamhouse.org (Africa OR Sahel OR security OR conflict OR defence OR defense OR geopolitics)'],
    "source_sipri": ['site:sipri.org (Africa OR arms transfers OR military spending OR weapons OR conflict OR security)'],
    "source_rand": ['site:rand.org (Africa OR national security OR military strategy OR defense OR defence OR conflict)'],
    "source_brookings": ['site:brookings.edu (Africa OR security OR foreign policy OR military OR conflict OR strategy)'],
    "source_atlantic_council": ['site:atlanticcouncil.org (Africa OR Sahel OR defense OR security OR geopolitics OR military)'],
    "source_rusi": ['site:rusi.org (Africa OR military OR defence OR defense OR security OR strategy OR conflict)'],
    "source_carnegie_endowment": ['site:carnegieendowment.org (Africa OR security OR foreign policy OR military OR geopolitics)'],
    "source_carnegie_middle_east": ['site:carnegie-mec.org (security OR defense OR military OR Middle East OR North Africa OR Libya)'],
    "source_crisis_group": ['site:crisisgroup.org (Africa OR Sahel OR Libya OR Sudan OR conflict OR security)'],
    "source_ecfr": ['site:ecfr.eu (Africa OR security OR defense OR defence OR geopolitics OR Middle East)'],
    "source_stimson": ['site:stimson.org (Africa OR security OR defense OR arms control OR military OR geopolitics)'],
    "source_wilson_center": ['site:wilsoncenter.org (Africa OR security OR military OR defense OR Middle East OR geopolitics)'],
    "source_cfr": ['site:cfr.org (Africa OR security OR military OR foreign policy OR conflict OR defense)'],
    "source_heritage": ['site:heritage.org (national security OR military OR defense OR Africa OR Middle East)'],
    "source_hudson": ['site:hudson.org (military OR defense OR security OR Africa OR Middle East OR geopolitics)'],
    "source_gmf": ['site:gmfus.org (Africa OR security OR defense OR geopolitics OR NATO OR military)'],
    "source_swp": ['site:swp-berlin.org (Africa OR security OR defense OR military OR geopolitics)'],
    "source_clingendael": ['site:clingendael.org (Africa OR Sahel OR security OR defense OR conflict)'],
    "source_ifri": ['site:ifri.org (Africa OR sécurité OR défense OR militaire OR géopolitique)'],
    "source_iris": ['site:iris-france.org (Afrique OR sécurité OR défense OR géopolitique OR militaire)'],
    "source_elcano": ['site:realinstitutoelcano.org (Africa OR security OR defense OR geopolitics OR military)'],
    "source_fiia": ['site:fiia.fi (security OR defense OR NATO OR geopolitics OR military)'],
    "source_lowy": ['site:lowyinstitute.org (Indo-Pacific OR security OR defense OR military OR geopolitics)'],
    "source_aspi": ['site:aspistrategist.org.au (defence OR defense OR military OR security OR Indo-Pacific)'],
    "source_orf": ['site:orfonline.org (security OR defense OR military OR Africa OR geopolitics)'],
    "source_iss_africa": ['site:issafrica.org (Africa OR Sahel OR security OR conflict OR military)'],
    "source_africa_center": ['site:africacenter.org (Africa OR security OR military OR Sahel OR conflict)'],
    "source_acss": ['site:africom.mil "Africa Center for Strategic Studies" (security OR Africa OR military)'],
    "source_idsa": ['site:idsa.in (defence OR defense OR security OR military OR Africa OR geopolitics)'],
    "source_nids": ['site:nids.mod.go.jp (security OR defense OR military OR Indo-Pacific)'],
    "source_kida": ['site:kida.re.kr (security OR defense OR military OR strategy)'],
    "source_nbr": ['site:nbr.org (Asia OR security OR defense OR military OR geopolitics)'],
    "source_taiwan_institute": ['site:indsr.org.tw (defense OR security OR military OR strategy OR Indo-Pacific)'],
    "source_clingendael_insights": ['site:clingendael.org/publication (Africa OR security OR conflict OR defense)']
}

TYPE_LABELS = {
    "deals": "صفقات التسلح الكبرى",
    "systems": "المنظومات والابتكارات العسكرية",
    "defense_economics": "الأمن الاقتصادي والجيو-اقتصادي",
    "military_transformation": "التحولات العسكرية والتنظيمية والتكنولوجية",
    "defense_strategy": "الاستراتيجيات والتحالفات والجاهزية الدفاعية",
    "regional_crisis": "الأزمات الإقليمية والتقييمات الجيوسياسية",
    "strategic_assessment": "التقديرات الاستراتيجية والأمنية"
}
TYPE_ORDER = list(TYPE_LABELS.keys())

TYPE_KEYWORDS = {
    "deals": [
        "صفقة تسلح", "صفقات أسلحة", "عقد دفاعي", "شراء أسلحة", "تصدير أسلحة",
        "تسليم معدات", "مقاتلة", "طائرة حربية", "دبابة", "غواصة", "فرقاطة",
        "منظومة دفاع جوي", "صاروخ", "ذخائر", "military deal", "arms deal",
        "defense contract", "defence contract", "weapons procurement", "fighter jet",
        "warship", "submarine", "frigate", "tank", "air defense", "missile system",
        "livraison d'armes", "contrat de défense", "avion de combat", "navire de guerre"
    ],
    "systems": [
        "منظومة عسكرية", "تقنية عسكرية", "ابتكار عسكري", "طائرة دون طيار",
        "أنظمة غير مأهولة", "روبوت عسكري", "ذكاء اصطناعي عسكري", "رادار",
        "military technology", "unmanned", "drone system", "autonomous warfare",
        "artificial intelligence", "robotic system", "radar system", "electronic warfare",
        "technologie militaire", "système autonome"
    ],
    "defense_economics": [
        "اقتصاد الدفاع", "الاقتصاد الدفاعي", "تمويل الدفاع", "تمويل عسكري",
        "صناعة الدفاع", "صناعة دفاعية", "الصناعة الدفاعية", "الصناعات الدفاعية",
        "صناعة السلاح", "الصناعات العسكرية", "التصنيع الدفاعي", "قاعدة صناعية دفاعية",
        "القاعدة الصناعية الدفاعية", "المعادن الحيوية",
        "سلاسل الإمداد", "تمويل التنمية", "النفوذ الاقتصادي", "الاستثمار الدفاعي",
        "defense economics", "defence economics", "defense industry", "defence industry",
        "defense financing", "military financing", "critical minerals", "supply chains",
        "economic statecraft", "defense production", "defence production",
        "financement de la défense", "industrie de défense"
    ],
    "military_transformation": [
        "إعادة هيكلة الجيش", "إعادة هيكلة القوات المسلحة", "قيادة عسكرية جديدة",
        "القيادات العسكرية", "القيادة والسيطرة", "الحرب الذاتية", "الأنظمة الذاتية",
        "الذكاء الاصطناعي", "التصنيع العسكري", "الإنتاج العسكري", "التحول العسكري",
        "military restructuring", "military command", "autonomous warfare",
        "artificial intelligence", "military reform", "force structure", "command and control",
        "military transformation", "defense reform", "defence reform",
        "réforme militaire", "restructuration militaire"
    ],
    "defense_strategy": [
        "استراتيجية دفاعية", "استراتيجية الأمن القومي", "الجاهزية الدفاعية",
        "التنقل العسكري", "النقل العسكري", "الإمداد اللوجستي", "التحالف العسكري",
        "تحالف دفاعي", "الردع", "الدفاع الجماعي", "ميزانية الدفاع", "الإنفاق الدفاعي",
        "defense strategy", "defence strategy", "national security strategy",
        "military mobility", "military logistics", "defense readiness", "defence readiness",
        "military alliance", "defense alliance", "collective defense", "defence spending",
        "budget militaire", "mobilité militaire", "alliance de défense"
    ],
    "regional_crisis": [
        "قطع العلاقات الدبلوماسية", "أزمة دبلوماسية", "أزمة إقليمية", "تصاعد التوتر",
        "نزاع إقليمي", "الحرب في", "وقف إطلاق النار", "محادثات سلام", "مفاوضات",
        "انقلاب عسكري", "صراع مسلح", "تدخل خارجي", "عقوبات", "السودان", "ليبيا",
        "الساحل والصحراء", "الصحراء الغربية", "قطع العلاقات", "تدهور العلاقات",
        "diplomatic crisis", "regional crisis", "armed conflict", "ceasefire",
        "peace talks", "military coup", "diplomatic relations", "regional tensions",
        "conflit régional", "crise diplomatique", "cessez-le-feu"
    ],
    "strategic_assessment": [
        "توازنات إقليمية", "توازن القوى", "تنافس استراتيجي", "تحولات جيوسياسية",
        "الأمن الإقليمي", "الأمن القومي", "السياسة الخارجية", "المصالح الاستراتيجية",
        "نفوذ إقليمي", "شراكة استراتيجية", "تداعيات أمنية", "موقف دولي",
        "geopolitical", "strategic competition", "regional security", "national security",
        "foreign policy", "strategic interests", "regional influence", "security implications",
        "geopolitique", "sécurité régionale", "politique étrangère"
    ]
}

def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as file:
            return json.load(file)
    except (OSError, json.JSONDecodeError):
        return default

def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as file:
        json.dump(value, file, ensure_ascii=False, indent=2)

def clean_text(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()

def parse_date(value):
    if not value:
        return None
    try:
        from email.utils import parsedate_to_datetime
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(TZ)
    except Exception:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(TZ)
        except Exception:
            return None

def decode_google_news_url(url):
    """Resolve Google News redirect links to the publisher's canonical article."""
    if not url or "news.google.com" not in url or gnewsdecoder is None:
        return url
    try:
        result = gnewsdecoder(url, interval=0.5)
        if result.get("success") and result.get("decoded_url"):
            return result["decoded_url"]
    except Exception as exc:
        print(f"Google News URL decoding failed: {type(exc).__name__}")
    return url


def get_article_text(url):
    if not url or not url.startswith(("http://", "https://")):
        return ""

    resolved_url = decode_google_news_url(url)
    urls_to_try = []
    for candidate_url in (resolved_url, url):
        if candidate_url and candidate_url not in urls_to_try:
            urls_to_try.append(candidate_url)

    for candidate_url in urls_to_try:
        try:
            response = requests.get(
                candidate_url,
                timeout=20,
                headers={
                    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                                  "(KHTML, like Gecko) Chrome/126.0 Safari/537.36",
                    "Accept-Language": "en-US,en;q=0.9,fr;q=0.8,ar;q=0.7"
                },
                allow_redirects=True
            )
            if response.status_code != 200 or not response.text:
                continue

            parser = LexborHTMLParser(response.text)
            # Capture JSON-LD article text before stripping non-content nodes.
            structured_parts = []
            for node in parser.css('script[type="application/ld+json"]'):
                raw = node.text(strip=True)
                if raw and any(token in raw.lower() for token in ('articlebody', 'articlebody', 'description')):
                    structured_parts.append(raw)

            for selector in ("script", "style", "nav", "header", "footer", "aside", "form"):
                for node in parser.css(selector):
                    node.decompose()

            article = parser.css_first("article") or parser.css_first("main") or parser.body
            article_text = clean_text(article.text(separator=" ", strip=True)) if article else ""

            # Try common publisher content containers if the generic article/main
            # element was a shell or navigation wrapper.
            if len(article_text) < 500:
                chunks = []
                for selector in (
                    '[itemprop="articleBody"]', '.article-body', '.article__body',
                    '.story-body', '.entry-content', '.post-content', '.article-content',
                    '[data-testid="article-body"]'
                ):
                    for node in parser.css(selector):
                        value = clean_text(node.text(separator=" ", strip=True))
                        if len(value) > len(article_text):
                            chunks.append(value)
                if chunks:
                    article_text = max(chunks, key=len)

            if len(article_text) < 500:
                meta_parts = []
                for selector in (
                    'meta[property="og:description"]',
                    'meta[name="description"]',
                    'meta[name="twitter:description"]'
                ):
                    node = parser.css_first(selector)
                    if node:
                        value = clean_text(node.attributes.get("content", ""))
                        if value:
                            meta_parts.append(value)
                if meta_parts:
                    article_text = clean_text(article_text + " " + " ".join(meta_parts))

            if len(article_text) >= 500:
                print(f"Extracted {len(article_text)} characters from {response.url}")
                return article_text[:12000]

            # A page may contain structured articleBody even when visible HTML
            # extraction fails; keep this as a last extraction path.
            for raw in structured_parts:
                try:
                    parsed = json.loads(raw)
                    objects = parsed if isinstance(parsed, list) else [parsed]
                    for obj in objects:
                        if not isinstance(obj, dict):
                            continue
                        body = clean_text(obj.get("articleBody") or obj.get("description"))
                        if len(body) >= 500:
                            print(f"Extracted {len(body)} characters from JSON-LD at {response.url}")
                            return body[:12000]
                except Exception:
                    continue

        except Exception as exc:
            print(f"Source extraction failed for {candidate_url}: {type(exc).__name__}")

    return ""


def title_tokens(value):
    """Normalize article headlines into informative tokens for related-story matching."""
    value = clean_text(value).lower()
    value = re.sub(r"[^\w\s]", " ", value, flags=re.UNICODE)
    stop = {
        "the", "and", "for", "with", "from", "into", "after", "amid", "over",
        "how", "why", "what", "new", "says", "said", "will", "its", "their",
        "من", "في", "على", "إلى", "الى", "عن", "مع", "بعد", "قبل", "هذا",
        "هذه", "ذلك", "التي", "الذي", "بين", "ضمن", "أمام", "امام", "حول",
        "قال", "تقول", "يقول", "خلال", "أكثر", "اكثر"
    }
    return {
        token for token in value.split()
        if len(token) > 2 and token not in stop
    }


def fetch_related_source_material(title, primary_url, max_sources=2):
    """Search for independent coverage of the same headline and extract its article text."""
    headers = {"User-Agent": "Mozilla/5.0 (compatible; AfricanSecurityObserver/1.0)"}
    base_tokens = title_tokens(title)
    query_terms = " ".join(clean_text(title).split()[:10])
    if not query_terms:
        return []

    try:
        response = requests.get(
            "https://news.google.com/rss/search",
            params={
                "q": query_terms + " when:7d",
                "hl": "en-US", "gl": "US", "ceid": "US:en"
            },
            timeout=12,
            headers=headers
        )
        if response.status_code != 200:
            print(f"Related-source search returned HTTP {response.status_code}")
            return []
        root = ET.fromstring(response.content)
    except Exception as exc:
        print(f"Related-source search failed: {type(exc).__name__}")
        return []

    candidates = []
    for entry in root.findall("./channel/item")[:8]:
        related_title = clean_text(unescape(re.sub(
            r"<[^>]+>", " ", entry.findtext("title") or ""
        )))
        wrapper_url = clean_text(entry.findtext("link") or "")
        description = clean_text(unescape(re.sub(
            r"<[^>]+>", " ", entry.findtext("description") or ""
        )))
        published = clean_text(entry.findtext("pubDate") or "")
        source_node = entry.find("source")
        source_name = clean_text(source_node.text if source_node is not None else "")
        if not related_title or not wrapper_url:
            continue

        related_tokens = title_tokens(related_title)
        shared = base_tokens & related_tokens
        similarity = len(shared) / max(1, min(len(base_tokens), len(related_tokens)))
        if len(shared) < 2 and similarity < 0.25:
            continue

        related_url = decode_google_news_url(wrapper_url)
        if not related_url or related_url == primary_url or "news.google.com" in related_url:
            continue
        candidates.append({
            "title": related_title,
            "description": description,
            "published": published,
            "source": source_name,
            "url": related_url,
            "google_news_url": wrapper_url,
            "_similarity": similarity,
            "_shared": len(shared)
        })

    candidates.sort(
        key=lambda item: (item["_shared"], item["_similarity"]),
        reverse=True
    )
    collected = []
    seen_urls = {primary_url}
    for item in candidates:
        if item["url"] in seen_urls:
            continue
        seen_urls.add(item["url"])
        body = get_article_text(item["url"])
        if len(body) < 500 and item.get("google_news_url"):
            body = get_article_text(item["google_news_url"])
        if len(body) < 500:
            continue
        collected.append({
            "title": item["title"][:450],
            "description": item["description"][:1200],
            "published": item["published"],
            "source": item["source"],
            "url": item["url"],
            "article_text": body[:9000]
        })
        print(
            f"Added related coverage: {item['title'][:100]} "
            f"({len(body)} chars; headline overlap={item['_shared']})"
        )
        if len(collected) >= max_sources:
            break
    return collected


def fetch_strategic_rss_items():
    """Fetch a small, recent, multilingual source pool for strategic topics."""
    collected = []
    seen = set()
    headers = {"User-Agent": "Mozilla/5.0 (compatible; AfricanSecurityObserver/1.0)"}
    for topic, queries in STRATEGIC_RSS_QUERIES.items():
        for query in queries:
            try:
                response = requests.get(
                    "https://news.google.com/rss/search",
                    params={"q": query + " when:7d", "hl": "en-US", "gl": "US", "ceid": "US:en"},
                    timeout=18,
                    headers=headers
                )
                if response.status_code != 200:
                    print(f"Strategic RSS unavailable for {topic}: HTTP {response.status_code}")
                    continue
                root = ET.fromstring(response.content)
                entries = root.findall("./channel/item")
                for entry in entries[:5 if topic.startswith('source_') else 4]:
                    title = clean_text(unescape(re.sub(r"<[^>]+>", " ", entry.findtext("title") or "")))
                    wrapper_url = clean_text(entry.findtext("link") or "")
                    description = clean_text(unescape(re.sub(
                        r"<[^>]+>", " ", entry.findtext("description") or ""
                    )))
                    published = clean_text(entry.findtext("pubDate") or "")
                    source_node = entry.find("source")
                    source = clean_text(source_node.text if source_node is not None else "")
                    if not title or not wrapper_url:
                        continue

                    # Follow Google's redirect so published source links point to
                    # the original publisher whenever the redirect is available.
                    article_url = decode_google_news_url(wrapper_url)
                    try:
                        redirected = requests.get(
                            article_url, timeout=8, headers=headers,
                            allow_redirects=True, stream=True
                        )
                        if redirected.url and redirected.url.startswith(("http://", "https://")):
                            article_url = redirected.url
                        redirected.close()
                    except Exception:
                        pass

                    if article_url in seen:
                        continue
                    seen.add(article_url)
                    collected.append({
                        "title": title,
                        "original_title": title,
                        "description": description,
                        "original_description": description,
                        "published": published,
                        "source": source,
                        "category": "strategic",
                        "_strategic_topic": topic,
                        "url": article_url,
                        "google_news_url": wrapper_url
                    })
            except Exception as exc:
                print(f"Strategic RSS search failed for {topic}: {type(exc).__name__}")
    print(f"Collected {len(collected)} supplemental strategic RSS items.")
    return collected

def score_types(item):
    title = clean_text(item.get("original_title") or item.get("title"))
    description = clean_text(
        item.get("original_description") or item.get("description") or item.get("summary")
    )
    title_lower = title.lower()
    combined = (title + " " + description).lower()
    scores = {}
    for kind, keywords in TYPE_KEYWORDS.items():
        score = 0
        for keyword in keywords:
            term = keyword.lower()
            if term in title_lower:
                score += 3
            elif term in combined:
                score += 1
        scores[kind] = score
    if item.get("category") == "defense":
        for kind in ("deals", "systems", "military_transformation", "defense_strategy"):
            scores[kind] += 2
        for kind in ("defense_economics", "regional_crisis", "strategic_assessment"):
            scores[kind] += 1

    # Raise stories with direct Tunisian or immediate-neighbour implications.
    regional_terms = [
        "تونس", "تونسي", "تونسيّة", "tunisia", "tunisian", "tunisie",
        "ليبيا", "ليبي", "libya", "libyan", "libye",
        "الجزائر", "جزائري", "algeria", "algerian", "algérie",
        "شمال إفريقيا", "north africa", "méditerranée", "mediterranean"
    ]
    if any(term in combined for term in regional_terms):
        scores["strategic_assessment"] += 5
        scores["regional_crisis"] += 3

    arms_terms = [
        "صفقة تسلح", "شراء أسلحة", "عقد دفاعي", "تسليم أسلحة",
        "military procurement", "arms deal", "weapons contract",
        "defence contract", "defense contract", "fighter jet", "air defence",
        "air defense", "missile system", "frigate", "submarine", "tank",
        "contrat d'armement", "contrat de défense", "avion de combat"
    ]
    if any(term in combined for term in arms_terms):
        scores["deals"] += 5

    # Defence-industrial roadmaps and domestic production programmes are
    # strategic economic/industrial developments even when no arms contract
    # or named weapon system is mentioned in the headline.
    defence_industry_terms = [
        "صناعة الدفاع", "صناعة دفاعية", "الصناعة الدفاعية", "الصناعات الدفاعية",
        "صناعة السلاح", "الصناعات العسكرية", "التصنيع الدفاعي",
        "defense industry", "defence industry", "defense industrial base",
        "defence industrial base", "military industry", "defense manufacturing",
        "industrie de défense", "industrie de l'armement"
    ]
    if any(term in combined for term in defence_industry_terms):
        scores["defense_economics"] += 8
        scores["defense_strategy"] += 3

    return scores

def candidate_score(item):
    scores = score_types(item)
    return max(scores.values(), default=0), scores

def select_candidates(items, checked):
    now = datetime.now(TZ)
    cutoff = now - timedelta(days=MAX_CARD_AGE_DAYS)
    candidates = []
    seen_urls = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        url = clean_text(item.get("url"))
        if not url or not url.startswith(("http://", "https://")):
            continue
        if url in checked or url in seen_urls:
            continue
        published = parse_date(item.get("published"))
        if published and published < cutoff:
            continue
        score, scores = candidate_score(item)
        # Center-specific searches already constrain results to security,
        # defense, strategy, or geopolitics. Allow a lower score for those
        # results so the generator has enough full-text candidates to try;
        # the strict text-extraction and card-quality gates remain unchanged.
        is_center_search = str(item.get("_strategic_topic", "")).startswith("source_")
        # Keep a wider fallback pool. The source-text extraction and strict
        # model-quality checks below remain mandatory, so broader selection
        # improves availability without allowing weak snippets to be published.
        if score < 1:
            continue
        seen_urls.add(url)
        copy = dict(item)
        copy["_score"] = score
        copy["_type_scores"] = scores
        copy["_url"] = url
        candidates.append(copy)

    # First diversify across research-center feeds, so one prolific publisher
    # cannot crowd every other center out of the morning/evening source packet.
    chosen = []
    chosen_urls = set()
    source_items = sorted(
        [item for item in candidates if str(item.get("_strategic_topic", "")).startswith("source_")],
        key=lambda item: (
            item["_score"],
            parse_date(item.get("published")) or datetime.min.replace(tzinfo=TZ)
        ),
        reverse=True
    )
    seen_source_topics = set()
    for item in source_items:
        topic = item.get("_strategic_topic")
        if topic in seen_source_topics:
            continue
        chosen.append(item)
        chosen_urls.add(item["_url"])
        seen_source_topics.add(topic)
        # Give several independent research centers a chance to supply
        # a full-text article, while leaving most slots for concrete current
        # strategic developments. The article-text and quality gates below
        # reject thin search snippets and unrelated results.
        if len(chosen) >= min(4, MAX_CANDIDATES):
            break

    # Fill remaining slots with a balanced mix of strategic topics.
    pools = {}
    for kind in TYPE_ORDER:
        pools[kind] = sorted(
            [
                item for item in candidates
                if not str(item.get("_strategic_topic", "")).startswith("source_")
                and item["_type_scores"].get(kind, 0) >= 2
            ],
            key=lambda item: (
                item["_type_scores"].get(kind, 0),
                parse_date(item.get("published")) or datetime.min.replace(tzinfo=TZ)
            ),
            reverse=True
        )
    # First pass takes one candidate per available topic; second pass adds a
    # second candidate per topic, keeping the source packet balanced.
    for round_index in range(2):
        for kind in TYPE_ORDER:
            pool = pools[kind]
            if len(pool) <= round_index:
                continue
            item = pool[round_index]
            if item["_url"] not in chosen_urls:
                chosen.append(item)
                chosen_urls.add(item["_url"])
    for item in sorted(
        candidates,
        key=lambda item: (
            str(item.get("_strategic_topic", "")).startswith("source_"),
            -item["_score"],
            -(parse_date(item.get("published")) or datetime.min.replace(tzinfo=TZ)).timestamp()
        )
    ):
        if len(chosen) >= MAX_CANDIDATES:
            break
        if item["_url"] not in chosen_urls:
            chosen.append(item)
            chosen_urls.add(item["_url"])
    return chosen[:MAX_CANDIDATES]

def sync_archive(data):
    """Create the year/month index for all strategic-card categories."""
    years = {}
    for kind in TYPE_ORDER:
        cards = data.get(kind, [])
        for card in cards:
            if not isinstance(card, dict):
                continue
            date_value = clean_text(card.get("date"))[:10]
            try:
                year, month, _day = date_value.split("-")
            except ValueError:
                continue
            card_id = clean_text(card.get("id")) or date_value
            relative_path = f"{year}-{month}/{card_id}.json"
            target = ARCHIVE_DIR / relative_path
            target.parent.mkdir(parents=True, exist_ok=True)
            archived = dict(card)
            archived["kind"] = kind
            archived["kind_label"] = TYPE_LABELS.get(kind, TYPE_LABELS["strategic_assessment"])
            save_json(target, archived)
            years.setdefault(year, {"year": year, "months": {}})
            years[year]["months"].setdefault(month, {"month": month, "cards": []})
            years[year]["months"][month]["cards"].append({
                "date": date_value,
                "title": clean_text(card.get("title")),
                "subject": clean_text(card.get("subject")),
                "slot": clean_text(card.get("slot")),
                "path": relative_path,
                "kind": kind,
                "kind_label": TYPE_LABELS.get(kind, TYPE_LABELS["strategic_assessment"])
            })

    output_years = []
    for year in sorted(years, reverse=True):
        months = []
        for month in sorted(years[year]["months"], reverse=True):
            cards = years[year]["months"][month]["cards"]
            cards.sort(key=lambda item: (item.get("date", ""), item.get("title", "")), reverse=True)
            months.append({"month": month, "cards": cards})
        output_years.append({"year": year, "months": months})
    save_json(ARCHIVE_DIR / "index.json", {
        "updated": datetime.now(TZ).isoformat(),
        "years": output_years
    })

def build_prompt(source_material, slot_label, window_label, date_label):
    today = datetime.now(TZ).strftime("%Y-%m-%d")
    return f"""
أنت رئيس تحرير ومحلل استراتيجي في «المرصد الإفريقي للأمن والدفاع». أعد بطاقة استراتيجية عربية موثقة حول تطور واحد، اعتماداً على المادة المصدرية الأساسية وما أضيف إليها من تغطية مستقلة للحدث نفسه. لا تخلط أحداثاً مختلفة. إذا لم تتوافر معلومات كافية لإعداد بطاقة موثوقة، أعد publish=false.

اختر تصنيفاً واحداً فقط بحسب جوهر الموضوع:
- deals: صفقات التسلح الكبرى والعقود والتسليمات والتعاون الصناعي المحدد.
- systems: المنظومات والابتكارات العسكرية والتقنيات والمعدات.
- defense_economics: اقتصاد الدفاع والتمويل والاستثمارات والمعادن الحيوية وسلاسل الإمداد.
- military_transformation: إعادة هيكلة القوات المسلحة والقيادات والعقيدة والتحولات التنظيمية والتكنولوجية.
- defense_strategy: الاستراتيجيات الدفاعية والتحالفات والجاهزية والنقل والإمداد والردع.
- regional_crisis: الأزمات الثنائية والإقليمية والنزاعات وتداعياتها.
- strategic_assessment: التقديرات الجيوسياسية والأمنية التي لا ينطبق عليها تصنيف أدق.

القالب إلزامي لكل بطاقة مستقبلية، سواء كان المصدر مؤسسة بحثية أو صحيفة أو وكالة أنباء أو جهة رسمية:

أولاً: حقل summary هو مقدمة البطاقة في فقرة واحدة، ويجب أن يتبع هذه الصيغة:
«نشرت [اسم المؤسسة البحثية أو الجهة الناشرة] يوم [التاريخ] مقالاً بعنوان "[العنوان الأصلي أو ترجمته الدقيقة]" تناولت فيه [أبرز المحاور بإيجاز]، وفيما يلي أبرز ما جاء في المقال أو التقرير أو البحث:»
- إذا كان المصدر مؤسسة بحثية، استخدم «نشرت [اسم المؤسسة]».
- إذا كان المصدر صحيفة أو وكالة أنباء، اذكر اسم الصحيفة أو الوكالة بدقة، ولا تصفها بأنها مؤسسة بحثية.
- استخدم تاريخ النشر الأصلي الواضح في المواد. إذا لم يتوفر تاريخ موثوق، لا تخترع تاريخاً؛ استخدم «في تاريخ غير محدد في المصدر».
- لا تخترع عنواناً أو جهة ناشرة. حافظ على العنوان الأصلي أو قدم ترجمة عربية أمينة.

ثانياً: sections يجب أن تضم خمسة عناصر بالضبط:
1. أربعة عناصر تحليلية مرقمة من 1 إلى 4، لكل عنصر عنوان موضوعي دقيق ومخصص لمضمون المصدر.
2. تحت كل عنوان من العناوين الأربعة، اكتب أربع نقاط بالضبط، وكل نقطة تبدأ بشرطة «- » في سطر مستقل. اجعل كل نقطة محددة وغنية بالمعلومات وتتناول جانباً مختلفاً.
3. العنصر الخامس عنوانه حرفياً «5. خلاصة استراتيجية لها علاقة بتونس». اكتب تحته فقرة تحليلية مترابطة تشرح الصلة الفعلية بين الموضوع وأمن تونس أو مصالحها أو جوارها أو خياراتها الاستراتيجية. إذا كانت الصلة محدودة أو غير مباشرة، قل ذلك بوضوح ولا تفتعل تهديداً أو توصية.

قواعد المحتوى والتحليل:
- يجب أن يتراوح طول البطاقة بين 600 و800 كلمة فعلية، بما في ذلك المقدمة والخلاصة. اكتب ما لا يقل عن 25 كلمة مفيدة في كل نقطة من النقاط الست عشرة، مع الحفاظ على اختلاف مضمون النقاط وعدم تكرارها. لا تكتفِ بعناوين أو جمل مقتضبة. إذا كانت المصادر لا تسند هذا القدر من التفصيل، أعد publish=false ولا تحاول بلوغ العدد بالحشو.
- فسّر الخلفية والدوافع والمصالح ومضمون التطور وآليات تنفيذه، ثم التداعيات والقيود والسيناريوهات عندما يوجد أساس مصدري.
- في صفقات السلاح والمنظومات، احتفظ بالتفاصيل التقنية والتعاقدية المهمة، وميّز بين مواصفات الشركة والأداء المثبت ميدانياً، وبين الإعلان والعقد والتنفيذ والتسليم.
- في الأزمات، انسب الاتهامات والادعاءات إلى أصحابها، ولا تعرضها كحقائق مستقلة دون أدلة.
- استخدم العربية الفصحى الرسمية. اشرح الاختصارات وأسماء المؤسسات والشركات والمنظومات عند أول ذكر بتعريف موجز بين قوسين.
- اكتب المبالغ بصيغة دقيقة، واستخدم «أورو» لا «يورو».
- لا تخترع أرقاماً أو تواريخ أو اقتباسات أو اتفاقات أو دوافع سرية أو تفاصيل غير موجودة في المصادر.
- ميّز بوضوح بين الوقائع الموثقة، وتصريحات الأطراف، وتحليل الكاتب، واستنتاجك.
- استخدم روابط المصادر الأصلية المتاحة فقط، ولا تخترع روابط أو مراجع.
- إذا كانت المادة سطحية أو متناقضة أو لا تسمح بأربع نقاط حقيقية في كل عنصر، أعد publish=false بدلاً من ملء الفراغ بالتكرار أو التخمين.
- لا تكتب أي شيء خارج JSON.

تاريخ اليوم في تونس: {today}
الفترة الزمنية المعتمدة: {window_label}
نوع المصدر: {slot_label}
لا تستخدم كلمتي «الآلية» أو «الآليات» في عنوان البطاقة. لا تضف تطوراً جديداً خارج الفترة الزمنية المحددة؛ يجوز استخدام مواد أقدم لفهم الحدث نفسه والتحقق من خلفيته فقط.

المواد المصدرية:
{json.dumps(source_material, ensure_ascii=False)}
"""

ARABIC_MONTHS = {
    1: "جانفي", 2: "فيفري", 3: "مارس", 4: "أفريل",
    5: "ماي", 6: "جوان", 7: "جويلية", 8: "أوت",
    9: "سبتمبر", 10: "أكتوبر", 11: "نوفمبر", 12: "ديسمبر"
}

def arabic_date_label(value):
    return f"{value.day} {ARABIC_MONTHS[value.month]} {value.year}"

def filter_items_for_slot(items, slot, now):
    """Select recent source items for event-driven generation, not fixed daily slots."""
    end = now
    start = now - timedelta(hours=48)
    slot_label = "من مصدر إخباري"
    window_label = f"آخر 48 ساعة حتى {now.strftime('%Y-%m-%d %H:%M')} بتوقيت تونس"

    filtered = []
    undated = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        published = parse_date(item.get("published"))
        # Keep undated official feed items eligible; their source text and
        # duplicate checks still apply. Dated items must be within 48 hours.
        if published is None:
            undated += 1
            filtered.append(item)
        elif start <= published <= end:
            filtered.append(item)
    print(
        f"Mode=event-driven; window={window_label}; "
        f"recent_items={len(filtered)}; undated_items={undated}"
    )
    return filtered, slot_label, window_label

def unpack_generated_card(output):
    """Normalize the fixed five-part strategic-card format and validate its bullet structure."""
    kind = clean_text(output.get("type"))
    subject = clean_text(output.get("title"))
    sections = [
        {"heading": clean_text(section.get("heading")), "text": str(section.get("text") or "").strip()}
        for section in output.get("sections", [])
        if isinstance(section, dict)
        and clean_text(section.get("heading"))
        and str(section.get("text") or "").strip()
    ]
    summary_text = str(output.get("summary") or "").strip()
    full_text = " ".join([summary_text] + [section["text"] for section in sections])
    word_count = len(re.findall(r"\S+", full_text))
    has_conclusion = (
        len(sections) == 5
        and "خلاصة استراتيجية" in sections[4]["heading"]
        and "تونس" in sections[4]["text"]
    )
    bullet_counts = [
        len(re.findall(r"(?m)^\s*-\s+", section["text"]))
        for section in sections[:4]
    ] if len(sections) == 5 else []
    title_ok = not re.search(r"الآلي(?:ة|ات)", subject)
    valid = (
        kind in TYPE_LABELS and bool(subject) and title_ok
        and len(summary_text) >= 100 and len(sections) == 5
        and all(count == 4 for count in bullet_counts)
        and has_conclusion and word_count >= 500
    )
    return kind, subject, sections, summary_text, word_count, has_conclusion, valid


def is_quota_or_rate_limit_error(exc):
    message = f"{type(exc).__name__}: {exc}".lower()
    return any(marker in message for marker in (
        "429", "resource_exhausted", "quota", "rate limit",
        "rate_limit", "too many requests", "requests per day"
    ))


def main():
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is missing. The workflow reuses the existing GitHub Actions secret.")

    # News cards are event-driven: the workflow checks frequently and creates
    # a separate card for each qualifying source item, rather than fixed morning
    # and evening slots.
    slot = "news"
    now = datetime.now(TZ)
    date_label = arabic_date_label(now)

    news = load_json(NEWS_FILE, {})
    items = news.get("items", []) if isinstance(news, dict) else []
    # Combine general strategic searches with a broad, code-only list of research-center feeds.
    items = list(items) + fetch_strategic_rss_items()
    items, slot_label, window_label = filter_items_for_slot(items, slot, now)

    default_data = {kind: [] for kind in TYPE_ORDER}
    default_data["checked_urls"] = []
    data = load_json(DATA_FILE, default_data)
    if not isinstance(data, dict):
        data = default_data
    for kind in TYPE_ORDER:
        if not isinstance(data.get(kind), list):
            data[kind] = []
    if not isinstance(data.get("checked_urls"), list):
        data["checked_urls"] = []
    if not isinstance(data.get("deferred_urls"), dict):
        data["deferred_urls"] = {}

    checked = set(clean_text(url) for url in data["checked_urls"] if clean_text(url))

    # One-time migration: older morning/evening runs could mark a recent source
    # as checked even when no card was published because the article was too
    # short. Retry current-window sources that have no corresponding saved card,
    # now that same-event source enrichment is available.
    if not data.get("event_driven_migration_v1"):
        saved_source_urls = {
            clean_text(source.get("url"))
            for kind in TYPE_ORDER
            for card in data.get(kind, [])
            if isinstance(card, dict)
            for source in card.get("sources", [])
            if isinstance(source, dict) and clean_text(source.get("url"))
        }
        current_source_urls = {
            clean_text(item.get("url"))
            for item in items
            if isinstance(item, dict) and clean_text(item.get("url"))
        }
        retryable_recent_urls = checked.intersection(current_source_urls) - saved_source_urls
        checked.difference_update(retryable_recent_urls)
        data["event_driven_migration_v1"] = True
        data["checked_urls"] = sorted(checked)[-1500:]
        save_json(DATA_FILE, data)
        print(
            "One-time event-driven migration complete: "
            f"re-enabled {len(retryable_recent_urls)} recent sources without saved cards."
        )

    sync_archive(data)

    # Duplicate prevention is source-URL based (checked_urls) and subject based;
    # several independent cards may be published on the same day.
    candidates = select_candidates(items, checked)
    coverage = {
        kind: sum(1 for candidate in candidates if candidate.get("_type_scores", {}).get(kind, 0) >= 2)
        for kind in TYPE_ORDER
    }
    print("Strategic candidate coverage by type: " + json.dumps(coverage, ensure_ascii=False))

    # Defer sources that recently failed extraction or generation. Without a
    # cooldown, the same first 12 candidates can monopolise every scheduled run.
    retry_window = timedelta(hours=24)
    retry_cutoff = datetime.now(TZ) - retry_window
    eligible_candidates = []
    deferred_count = 0
    for candidate in candidates:
        candidate_url = clean_text(candidate.get("_url"))
        last_attempt = data["deferred_urls"].get(candidate_url)
        if last_attempt:
            try:
                attempted_at = datetime.fromisoformat(str(last_attempt))
                if attempted_at.tzinfo is None:
                    attempted_at = attempted_at.replace(tzinfo=TZ)
                if attempted_at > retry_cutoff:
                    deferred_count += 1
                    continue
            except (TypeError, ValueError):
                pass
        eligible_candidates.append(candidate)
    candidates = eligible_candidates
    if deferred_count:
        print(f"Deferred {deferred_count} recently failed strategic sources; they remain eligible after 24 hours.")

    if not candidates:
        print(f"No new, sufficiently relevant source articles are ready for review in the {slot_label} period; no card will be fabricated.")
        return

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=180000)
    )
    schema = {
        "type": "object",
        "properties": {
            "publish": {"type": "boolean"},
            "type": {"type": "string", "enum": TYPE_ORDER},
            "title": {"type": "string"},
            "region": {"type": "string"},
            "summary": {"type": "string"},
            "sections": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "heading": {"type": "string"},
                        "text": {"type": "string"}
                    },
                    "required": ["heading", "text"]
                }
            },
            "source_urls": {"type": "array", "items": {"type": "string"}}
        },
        "required": ["publish", "type", "title", "region", "summary", "sections", "source_urls"]
    }

    published_count = 0
    reviewed_count = 0
    # One source article -> one independent card. Process several per run;
    # frequent scheduled runs continue with remaining unchecked candidates.
    for index, item in enumerate(candidates, start=1):
        if index > 12:
            print("Per-run source-review limit reached (12); remaining sources stay eligible for the next run.")
            break
        if published_count >= MAX_CARDS_PER_RUN:
            print(f"Per-run publication limit reached ({MAX_CARDS_PER_RUN}); remaining sources stay eligible for the next run.")
            break

        url = item["_url"]
        title_original = clean_text(item.get("original_title") or item.get("title"))
        description = clean_text(
            item.get("original_description") or item.get("description") or item.get("summary")
        )
        body = get_article_text(url)

        # Enrich short articles with independently published coverage of the same
        # event. Never substitute unrelated articles merely to reach a word count.
        related_material = []
        if len(body) < 2500:
            related_material = fetch_related_source_material(
                title_original, url, max_sources=2
            )

        if len(body) < 500 and len(description) < 350:
            alternate_url = clean_text(item.get("google_news_url"))
            if alternate_url and alternate_url != url:
                body = get_article_text(alternate_url)

        total_readable = len(body) + sum(
            len(source.get("article_text", "")) for source in related_material
        )
        if total_readable < 2000 and len(description) < 350:
            print(
                f"Skipping source with insufficient readable material "
                f"(combined_body={total_readable}, description={len(description)}); "
                f"will remain eligible for a later run: {title_original[:120]}"
            )
            data["deferred_urls"][url] = datetime.now(TZ).isoformat(timespec="seconds")
            reviewed_count += 1
            continue

        scores = item.get("_type_scores", {})
        likely_types = [
            TYPE_LABELS[kind] for kind in TYPE_ORDER
            if scores.get(kind, 0) >= 2
        ]
        source_material = [{
            "id": index,
            "title": title_original[:450],
            "description": description[:1600],
            "published": clean_text(item.get("published")),
            "source": clean_text(item.get("source")),
            "category_from_feed": clean_text(item.get("category")),
            "possible_topics": likely_types,
            "url": url,
            "article_text": body[:12000]
        }]
        for related_index, related in enumerate(related_material, start=1):
            source_material.append({
                "id": f"{index}-related-{related_index}",
                "title": related["title"],
                "description": related["description"],
                "published": related["published"],
                "source": related["source"],
                "url": related["url"],
                "article_text": related["article_text"]
            })

        base_prompt = build_prompt(source_material, slot_label, window_label, date_label)
        try:
            result = client.interactions.create(
                model=MODEL,
                input=base_prompt,
                response_format={"type": "text", "mime_type": "application/json", "schema": schema},
                generation_config={"temperature": 0.2, "thinking_level": "low", "max_output_tokens": 12000}
            )
            output = json.loads(result.output_text or "{}")
        except Exception as exc:
            # A transient model/API error must not permanently blacklist the source.
            print(f"Strategic-card generation failed for one article: {type(exc).__name__}")
            data["deferred_urls"][url] = datetime.now(TZ).isoformat(timespec="seconds")
            if is_quota_or_rate_limit_error(exc):
                print("Gemini quota/rate limit reached; stopping this run without another model request.")
                break
            continue

        reviewed_count += 1
        if not output.get("publish"):
            data["deferred_urls"].pop(url, None)
            checked.add(url)
            data["checked_urls"] = list(checked)[-1500:]
            save_json(DATA_FILE, data)
            sync_archive(data)
            print(f"Source rejected as insufficient for a reliable standalone card: {title_original[:120]}")
            continue

        kind, subject, sections, summary_text, word_count, has_conclusion, valid = unpack_generated_card(output)

        # A structurally incomplete first draft is not a reason to defer a
        # well-sourced strategic event for another six-hour cycle. Request one
        # focused repair, preserving the source material and all editorial rules.
        if not valid:
            print(
                f"First draft failed quality validation (words={word_count}, sections={len(sections)}); "
                "requesting one structured revision."
            )
            repair_prompt = (
                base_prompt
                + "\\n\\nالمسودة الأولى التي أعدتها:\\n"
                + json.dumps(output, ensure_ascii=False)
                + "\\n\\nأعد صياغة البطاقة الآن مع الالتزام الحرفي بشروط القالب. "
                  "يجب أن يكون الناتج بين 600 و800 كلمة، وأن يتضمن خمسة أقسام بالضبط: "
                  "أربعة أقسام تحليلية، في كل قسم أربع نقاط منفصلة تبدأ بـ - ، "
                  "ثم قسم خامس بعنوان «5. خلاصة استراتيجية لها علاقة بتونس» في فقرة مترابطة. "
                  "لا تختصر النقاط ولا تحذف أي قسم. لا تضف وقائع غير موجودة في المصادر. "
                  "أعد JSON فقط وفق المخطط نفسه."
            )
            try:
                repaired = client.interactions.create(
                    model=MODEL,
                    input=repair_prompt,
                    response_format={"type": "text", "mime_type": "application/json", "schema": schema},
                    generation_config={"temperature": 0.2, "thinking_level": "low", "max_output_tokens": 12000}
                )
                output = json.loads(repaired.output_text or "{}")
                kind, subject, sections, summary_text, word_count, has_conclusion, valid = unpack_generated_card(output)
            except Exception as exc:
                print(f"Strategic-card revision failed: {type(exc).__name__}")
                data["deferred_urls"][url] = datetime.now(TZ).isoformat(timespec="seconds")
                if is_quota_or_rate_limit_error(exc):
                    print("Gemini quota/rate limit reached during revision; source remains eligible for a later run.")
                    break
                continue

        if not valid:
            print(
                f"Revised card still failed quality validation (words={word_count}, sections={len(sections)}); "
                "source remains unchecked and is deferred for 24 hours."
            )
            data["deferred_urls"][url] = datetime.now(TZ).isoformat(timespec="seconds")
            continue

        existing_cards = [
            existing
            for category in TYPE_ORDER
            for existing in data.get(category, [])
            if isinstance(existing, dict)
        ]
        subject_key = re.sub(r"\W+", "", subject.lower())
        if any(
            re.sub(r"\W+", "", clean_text(existing.get("subject") or existing.get("title")).lower()) == subject_key
            for existing in existing_cards
        ):
            print(f"Duplicate strategic subject skipped: {subject}")
            data["deferred_urls"].pop(url, None)
            checked.add(url)
            data["checked_urls"] = list(checked)[-1500:]
            save_json(DATA_FILE, data)
            sync_archive(data)
            continue

        publication_title = f"بطاقة استراتيجية من مصدر إخباري — {subject}"
        card = {
            "id": datetime.now(TZ).strftime("%Y%m%d%H%M%S") + "_" + re.sub(r"[^a-zA-Z0-9]", "", __import__("hashlib").sha1(url.encode("utf-8")).hexdigest())[:8],
            "slot": slot,
            "type": kind,
            "kind": kind,
            "kind_label": TYPE_LABELS[kind],
            "title": publication_title,
            "subject": subject,
            "date": now.strftime("%Y-%m-%d"),
            "region": clean_text(output.get("region")),
            "summary": f"موضوع البطاقة: {subject}. {summary_text}",
            "sections": sections,
            "sources": [
                {
                    "title": source.get("source") or source.get("title") or title_original,
                    "url": source.get("url") or url
                }
                for source in source_material
                if source.get("url")
            ]
        }

        data[kind].append(card)
        data[kind] = data[kind][-MAX_ARCHIVE_CARDS_PER_TYPE:]
        data["deferred_urls"].pop(url, None)
        checked.add(url)
        data["checked_urls"] = list(checked)[-1500:]
        save_json(DATA_FILE, data)
        sync_archive(data)
        published_count += 1
        print(f"Published independent strategic card: {subject} ({TYPE_LABELS[kind]}; approx. {word_count} words)")

    # Keep the retry ledger bounded while preserving the newest deferred URLs.
    data["deferred_urls"] = dict(list(data["deferred_urls"].items())[-1500:])
    save_json(DATA_FILE, data)
    print(f"Strategic-card run complete: published={published_count}; reviewed={reviewed_count}; candidates={len(candidates)}.")

if __name__ == "__main__":
    main()
