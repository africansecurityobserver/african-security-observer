import json
import os
import re
import hashlib
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

import requests
from google import genai
from google.genai import types

ROOT = Path(__file__).resolve().parent.parent
TZ = ZoneInfo("Africa/Tunis")
MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
NEWS_FILE = ROOT / "news.json"
ARCHIVE = ROOT / "monthly_assessments" / "archive"
INDEX = ARCHIVE / "index.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; AfricanSecurityObserver/1.0)"}
MAX_ITEMS_PER_REGION = 22

EXPECTED = [
    "المقدمة", "شمال إفريقيا", "بقية دول إفريقيا",
    "أوروبا والفضاء الأطلسي", "الشرق الأوسط",
    "الولايات المتحدة", "بقية دول العالم",
    "الاتجاهات الاستراتيجية والسيناريوهات الممكنة",
    "حوصلة استراتيجية وربط بتونس",
]
MONTHS = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
          "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"]
REGIONS = [
    ("شمال إفريقيا", '"Tunisia" OR "Libya" OR "Algeria" OR "Morocco" OR "Egypt" OR "North Africa"'),
    ("بقية دول إفريقيا", 'Africa OR Sahel OR Sudan OR Somalia OR Ethiopia OR Congo OR Nigeria OR "West Africa"'),
    ("أوروبا والفضاء الأطلسي", 'Europe OR NATO OR Ukraine OR Russia OR France OR Germany OR Britain OR "European Union"'),
    ("الشرق الأوسط", '"Middle East" OR Israel OR Iran OR Lebanon OR Syria OR Iraq OR Yemen OR Gulf'),
    ("الولايات المتحدة", '"United States" OR Pentagon OR "US defense" OR "American foreign policy"'),
    ("بقية دول العالم", 'Asia OR China OR Taiwan OR Japan OR India OR Pakistan OR "South Korea" OR "North Korea" OR Australia OR Indonesia OR Philippines OR Vietnam OR "South China Sea" OR Brazil OR Argentina OR Chile OR Colombia OR "South America" OR "Latin America"'),
    ("الأمن والتحالفات الدولية", 'NATO OR "United Nations" OR "African Union" OR "arms control" OR "defense industry" OR "military technology"'),
]
UNREST = '(protest OR protests OR demonstration OR riot OR "civil unrest" OR "political crisis" OR terrorism OR coup OR "state of emergency")'


def clean(value):
    value = re.sub(r"<[^>]+>", " ", str(value or ""))
    return re.sub(r"\s+", " ", value).strip()


def target_month():
    requested = os.getenv("ASSESSMENT_MONTH", "").strip()
    if requested:
        try:
            year, month = map(int, requested.split("-"))
            return date(year, month, 1)
        except Exception as exc:
            raise RuntimeError("ASSESSMENT_MONTH must use YYYY-MM.") from exc
    today = datetime.now(TZ).date()
    return (today.replace(day=1) - timedelta(days=1)).replace(day=1)


def month_end(first):
    if first.month == 12:
        return date(first.year + 1, 1, 1) - timedelta(days=1)
    return date(first.year, first.month + 1, 1) - timedelta(days=1)


def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def parse_date(value):
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=TZ)
        return parsed.astimezone(TZ)
    except Exception:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(TZ)
        except Exception:
            return None


def fetch_month_news(first, last):
    """Fetch region-balanced news for the entire target month from Google/Bing RSS."""
    start_dt = datetime.combine(first, datetime.min.time(), TZ)
    end_dt = datetime.combine(last + timedelta(days=1), datetime.min.time(), TZ)
    collected, seen = [], set()
    for region, query in REGIONS:
        regional = []
        queries = [query, f"{query} {UNREST}"]
        for search_query in queries:
            encoded = quote_plus(f"({search_query}) after:{first.isoformat()} before:{(last + timedelta(days=1)).isoformat()}")
            feeds = [
                ("Google News RSS", "https://news.google.com/rss/search?q=" + encoded + "&hl=en-US&gl=US&ceid=US:en"),
                ("Bing News RSS", "https://www.bing.com/news/search?q=" + encoded + "&format=rss"),
            ]
            for feed_name, url in feeds:
                before_feed_count = len(regional)
                try:
                    response = requests.get(url, headers=HEADERS, timeout=18)
                    response.raise_for_status()
                    root = ET.fromstring(response.content)
                    for node in root.findall(".//item"):
                        title = clean(node.findtext("title"))
                        link = clean(node.findtext("link"))
                        description = clean(node.findtext("description"))
                        published_raw = clean(node.findtext("pubDate"))
                        published_dt = parse_date(published_raw)
                        if not title or not link:
                            continue
                        if published_dt and not (start_dt <= published_dt < end_dt):
                            continue
                        key = link.split("&")[0]
                        if key in seen:
                            continue
                        seen.add(key)
                        source_node = node.find("source")
                        source = clean(source_node.text if source_node is not None else "") or feed_name
                        regional.append({
                            "region": region, "title": title, "summary": description[:1000],
                            "url": link, "source": source,
                            "published": published_dt.isoformat(timespec="minutes") if published_dt else published_raw
                        })
                    # Continue to Bing when a provider returns HTTP 200 but no usable items.
                    if len(regional) > before_feed_count:
                        break
                except Exception as exc:
                    print(f"Monthly RSS query failed ({feed_name}; {region}): {type(exc).__name__}: {exc}")
        regional.sort(key=lambda x: x.get("published", ""), reverse=True)
        collected.extend(regional[:MAX_ITEMS_PER_REGION])

    # Add recent stories already collected by the site's news pipeline when their dates
    # fall within the target month. This is a supplemental source, not the only news input.
    existing = load_json(NEWS_FILE, {})
    for item in existing.get("items", []) if isinstance(existing, dict) else []:
        published = parse_date(item.get("published"))
        if not published or not (start_dt <= published < end_dt):
            continue
        url = item.get("url", "")
        key = url.split("&")[0]
        if not url or key in seen:
            continue
        seen.add(key)
        collected.append({
            "region": item.get("region") or item.get("category") or "أخبار دولية",
            "title": clean(item.get("title") or item.get("original_title")),
            "summary": clean(item.get("description") or item.get("original_description"))[:1000],
            "url": url, "source": clean(item.get("source")),
            "published": published.isoformat(timespec="minutes")
        })
    collected.sort(key=lambda x: x.get("published", ""), reverse=True)
    print(f"Monthly news collected: {len(collected)}")
    return collected[:180]


def load_monthly_index():
    return load_json(INDEX, {"updated": "", "years": []})


def add_to_index(card):
    index = load_monthly_index()
    year, month = card["date"][:4], card["date"][5:7]
    y = next((v for v in index.get("years", []) if str(v.get("year")) == year), None)
    if y is None:
        y = {"year": year, "months": []}
        index.setdefault("years", []).append(y)
    m = next((v for v in y.get("months", []) if str(v.get("month")) == month), None)
    if m is None:
        m = {"month": month, "cards": []}
        y.setdefault("months", []).append(m)
    m["cards"] = [x for x in m.get("cards", []) if x.get("path") != card["path"]]
    m["cards"].append({
        "date": card["date"], "title": card["title"], "subject": card["subject"],
        "slot": "monthly", "path": card["path"], "kind": "monthly_assessment",
        "kind_label": "التقديرات الشهرية الشاملة"
    })
    index["years"] = sorted(index["years"], key=lambda x: str(x["year"]), reverse=True)
    for y0 in index["years"]:
        y0["months"] = sorted(y0.get("months", []), key=lambda x: str(x["month"]), reverse=True)
        for m0 in y0["months"]:
            m0["cards"] = sorted(m0.get("cards", []), key=lambda x: x.get("date", ""), reverse=True)
    index["updated"] = datetime.now(TZ).isoformat(timespec="seconds")
    save_json(INDEX, index)


def build_prompt(first, last, news):
    news_block = "\n".join(
        f"- [{item.get('published')}] [{item.get('region')}] {item.get('title')} — "
        f"{item.get('summary', '')[:650]} (المصدر: {item.get('source')}; الرابط: {item.get('url')})"
        for item in news
    ) or "لم تتوفر نتائج إخبارية قابلة للتحقق للفترة المستهدفة."
    return f"""
أنت رئيس تحرير قسم التقديرات الاستراتيجية في «المرصد الإفريقي للأمن والدفاع».
أنجز تقديراً استراتيجياً شهرياً شاملاً باللغة العربية للفترة {first.isoformat()} إلى {last.isoformat()}.

أعد تركيب أحداث الشهر واستخرج الاتجاهات والتحولات وروابطها الاستراتيجية. ميّز بين الوقائع الموثقة والاستنتاجات والسيناريوهات. لا تختلق أرقاماً أو صفقات أو نوايا أو أحداثاً، ولا تعتبر عنوان الخبر وحده دليلاً على تفاصيل غير واردة. إذا كانت المعلومات محدودة، صرّح بذلك وقدّم تقديراً متحفظاً.

اكتب تسعة أقسام بالضبط وبالعناوين الحرفية التالية:
1. المقدمة
2. شمال إفريقيا
3. بقية دول إفريقيا
4. أوروبا والفضاء الأطلسي
5. الشرق الأوسط
6. الولايات المتحدة
7. بقية دول العالم
8. الاتجاهات الاستراتيجية والسيناريوهات الممكنة
9. حوصلة استراتيجية وربط بتونس

القسم الأول: المقدمة نص استرسالي متصل في حقل text، بلا مطات. عرّف بالشهر والسنة والفترة الزمنية والغاية من البطاقة ومنهجها ونطاقها. اختم حرفياً: «وفي ما يلي أهم ما تم تسجيله».

الأقسام 2 إلى 8: خمسة bullets بالضبط في كل قسم، مرتبة على التوالي: (1) المستجدات الأمنية والعسكرية والعمليات والقدرات والتسلح؛ (2) الشأن السياسي والتحالفات والعلاقات والتفاهمات والتنافس على النفوذ؛ (3) أنشطة الجماعات المسلحة والإرهابية وشبكات الجريمة والتهديدات غير النظامية حيث تتوفر معطيات؛ (4) الأوضاع الاجتماعية والإنسانية والصحية والاقتصادية ذات الأثر الأمني؛ (5) مطة ختامية تلخص الدلالات الاستراتيجية للقسم في 3 إلى 4 أسطر.

كل مطة شمولية تحليلية، لا تختزل في دولة واحدة، ويمكن ذكر دول وأطراف وأرقام وتواريخ كأمثلة موثقة. اجمع الوقائع والمؤشرات ذات الصلة واشرح أثرها ودلالتها، ولا تكتف بعناوين أخبار. اجعل كل نقطة مفصلة (نحو 45-75 كلمة) وتجنب التكرار.

نطاق الأقسام: شمال إفريقيا يشمل تونس وليبيا والجزائر والمغرب ومصر والفضاء المغاربي والساحلي والمتوسطي والحدود والهجرة والأمن البحري. بقية إفريقيا تشمل الساحل والقرن الإفريقي والوسط والغرب والجنوب. أوروبا تشمل الدفاع الأوروبي والناتو وأوكرانيا وروسيا والعلاقات عبر الأطلسي. الشرق الأوسط يشمل توازنات القوى والنزاعات والممرات البحرية والطاقة. الولايات المتحدة تغطي سياستها الخارجية والدفاعية والتحولات المؤسسية والعسكرية وأثرها العالمي. بقية دول العالم تشمل آسيا وأستراليا وأمريكا الجنوبية، مع الصين واليابان والهند والكوريتين وباكستان وجنوب شرق آسيا وأستراليا والبرازيل والأرجنتين وتشيلي وكولومبيا، ولا تكرر الولايات المتحدة إلا للضرورة. القسم الثامن يستخرج الاتجاهات العابرة للأقاليم، مثل التحالفات والتسلح والتكنولوجيا العسكرية والطاقة والغذاء والملاحة والتنافس على الموارد، ويعرض سيناريوهات وشروط تحققها ومؤشرات الإنذار المبكر.

القسم التاسع: حقل text فقط، فقرتان لا غير يفصل بينهما سطر فارغ. الفقرة الأولى حوصلة عامة للتحولات والاتجاهات وموازين القوى والتهديدات والفرص، في أربعة أسطر تقريباً. الفقرة الثانية تربط النتائج كلها بتونس، بما يشمل الأمن القومي والحدود وليبيا والجزائر والمتوسط والهجرة والطاقة والاقتصاد والشراكات والجاهزية، مع أولويات عملية للمراقبة والاستجابة، في أربعة أسطر تقريباً. اربط تونس أيضاً بالتطورات العالمية ذات الأثر الفعلي عليها.

اكتب summary من 120 إلى 160 كلمة عربية، يعرض أهم الاستنتاجات ولا يكرر المقدمة.
أعد JSON فقط بالحقول title وsubject وsummary وsections وcoverage_note. sections تسعة عناصر. القسم الأول والتاسع يحتويان heading وtext فقط. الأقسام 2 إلى 8 تحتوي heading وbullets (خمسة نصوص بالضبط). coverage_note تشرح عدد المواد وتوزيعها الجغرافي وحدود التغطية الفعلية.

الأخبار المجمعة للفترة ({len(news)} مادة):
{news_block}
"""


def main():
    first = target_month()
    last = month_end(first)
    month_slug = hashlib.sha1(f"{first:%Y-%m}".encode()).hexdigest()[:10]
    month_path = ARCHIVE / f"{first:%Y-%m}/{last:%Y%m%d}_{month_slug}.json"
    if month_path.exists() and os.getenv("FORCE_MONTHLY") != "1":
        existing = load_json(month_path, {})
        existing_sections = existing.get("sections", []) if isinstance(existing, dict) else []
        already_detailed = (
            len(existing_sections) == 9
            and isinstance(existing_sections[0].get("text"), str)
            and existing_sections[0].get("text", "").rstrip().endswith("وفي ما يلي أهم ما تم تسجيله")
            and all(isinstance(existing_sections[i], dict)
                    and isinstance(existing_sections[i].get("bullets"), list)
                    and len(existing_sections[i]["bullets"]) == 5 for i in range(1, 8))
            and isinstance(existing_sections[8].get("text"), str)
            and len([p for p in existing_sections[8].get("text", "").split("\n\n") if p.strip()]) == 2
        )
        if already_detailed:
            print(f"Monthly assessment already has nine sections and five bullets per section for {first:%Y-%m}; skipping duplicate run.")
            return
        print(f"Existing monthly assessment for {first:%Y-%m} is in legacy narrative format; regenerating.")
    news = fetch_month_news(first, last)
    print(f"Monthly inputs: news_items={len(news)}")

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is missing; cannot generate the analytical monthly report.")
    client = genai.Client(api_key=api_key)
    schema = {
        "type": "object",
        "properties": {
            "title": {"type": "string"}, "subject": {"type": "string"},
            "summary": {"type": "string"}, "coverage_note": {"type": "string"},
            "sections": {"type": "array", "items": {"type": "object",
                "properties": {
                    "heading": {"type": "string"},
                    "text": {"type": "string"},
                    "bullets": {"type": "array", "items": {"type": "string"}, "minItems": 5, "maxItems": 5}
                },
                "required": ["heading"]}}
        },
        "required": ["title", "subject", "summary", "coverage_note", "sections"]
    }
    last_error = None
    output = None
    for attempt in range(1, 4):
        try:
            response = client.models.generate_content(
                model=MODEL,
                contents=build_prompt(first, last, news),
                config=types.GenerateContentConfig(
                    response_mime_type="application/json", response_schema=schema,
                    temperature=0.25, max_output_tokens=24000
                )
            )
            output = json.loads(response.text or "{}")
            break
        except Exception as exc:
            last_error = exc
            print(f"Gemini generation attempt {attempt}/3 failed: {type(exc).__name__}: {exc}")
    if output is None:
        raise RuntimeError(f"Monthly report generation failed after 3 attempts: {last_error}")

    sections = output.get("sections", [])

    def normalize_heading(value):
        value = clean(value)
        value = re.sub(r"^\s*[0-9٠-٩۰-۹]+\s*[.\-):：]*\s*", "", value)
        value = value.translate(str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي"}))
        value = re.sub(r"[\u064B-\u065F\u0670]", "", value)  # Ignore Arabic diacritics in generated headings.
        value = re.sub(r"[^\w\s]", " ", value, flags=re.UNICODE)
        return re.sub(r"\s+", " ", value).strip()

    actual_headings = [clean(x.get("heading")) for x in sections if isinstance(x, dict)]
    print("Monthly generated section headings:", json.dumps(actual_headings, ensure_ascii=False))
    normalized_expected = [normalize_heading(x) for x in EXPECTED]
    normalized_actual = [normalize_heading(x) for x in actual_headings]
    headings_valid = (
        len(normalized_actual) == 9
        and all(actual.startswith(expected) for actual, expected in zip(normalized_actual, normalized_expected))
    )
    if not headings_valid:
        raise RuntimeError("Monthly assessment failed the nine-section heading check: " + json.dumps(actual_headings, ensure_ascii=False))
    intro = sections[0].get("text", "") if isinstance(sections[0], dict) else ""
    if not isinstance(intro, str) or not intro.strip().endswith("وفي ما يلي أهم ما تم تسجيله"):
        raise RuntimeError("The introduction must be continuous prose and end with the exact required phrase.")
    if sections[0].get("bullets") is not None:
        raise RuntimeError("The introduction must not contain bullet points.")
    for section in sections[1:8]:
        bullets = section.get("bullets") if isinstance(section, dict) else None
        if not isinstance(bullets, list) or len(bullets) != 5:
            raise RuntimeError("Sections 2-8 must each contain exactly five bullet points: " + clean(section.get("heading") if isinstance(section, dict) else ""))
        lengths = [len(clean(point).split()) for point in bullets]
        if any(length < 25 for length in lengths):
            raise RuntimeError("Monthly bullet point is too short; expected at least 25 words: " + json.dumps({"heading": section.get("heading"), "lengths": lengths}, ensure_ascii=False))
        if section.get("text") is not None:
            raise RuntimeError("Sections 2-8 must use bullets, not text.")
    conclusion = sections[8].get("text", "") if isinstance(sections[8], dict) else ""
    paragraphs = [part.strip() for part in conclusion.split("\n\n") if part.strip()]
    if not isinstance(conclusion, str) or len(paragraphs) != 2:
        raise RuntimeError("The final section must contain exactly two prose paragraphs.")
    if sections[8].get("bullets") is not None:
        raise RuntimeError("The final section must use two prose paragraphs, not bullets.")
    for paragraph in paragraphs:
        sentence_count = len([x for x in re.split(r"(?<=[.!؟])\s+", paragraph) if x.strip()])
        if sentence_count < 3:
            raise RuntimeError("Each final paragraph must contain a developed analytical conclusion.")
    summary = clean(output.get("summary"))
    if len(summary.split()) < 120:
        # Recover a short model summary from the validated analytical bullets instead
        # of aborting an otherwise complete nine-section assessment.
        sentence_groups = []
        for section in sections[1:8]:
            bullet_text = clean(section["bullets"][0])
            sentences = [s.strip() for s in re.split(r"(?<=[.!؟])\s+|؛\s+", bullet_text) if s.strip()]
            sentence_groups.append(sentences or [bullet_text])
        selected = [group[0] for group in sentence_groups]
        summary = " ".join(selected)
        word_count = len(summary.split())
        depth = 1
        while word_count < 120 and any(len(group) > depth for group in sentence_groups):
            additions = [group[depth] for group in sentence_groups if len(group) > depth]
            summary += " " + " ".join(additions)
            word_count = len(summary.split())
            depth += 1
        if word_count > 160:
            words = summary.split()
            summary = " ".join(words[:160])
        if len(summary.split()) < 80:
            raise RuntimeError("Could not construct a sufficiently detailed executive summary from the validated sections.")
        print(f"Executive summary repaired from section analysis: {len(summary.split())} words.")

    date_tag = last.isoformat()
    slug = hashlib.sha1(f"{first:%Y-%m}".encode()).hexdigest()[:10]
    relative_path = f"{first:%Y-%m}/{last:%Y%m%d}_{slug}.json"
    title = clean(output.get("title")) or f"التقدير الشهري الشامل — {MONTHS[first.month - 1]} {first.year}"
    source_map = {}
    for item in news:
        url = item.get("url")
        if url and url not in source_map:
            source_map[url] = {"title": item.get("title", url), "url": url}
    coverage = clean(output.get("coverage_note"))
    if not coverage:
        coverage = f"اعتمد التقدير على {len(news)} مادة إخبارية جُمعت للفترة المستهدفة؛ وتُقرأ النتائج في ضوء التوزيع الجغرافي الفعلي للمواد وحدود المصادر المتاحة."
    card = {
        "id": slug, "kind": "monthly_assessment",
        "kind_label": "التقديرات الشهرية الشاملة",
        "title": title,
        "subject": clean(output.get("subject")) or "التقدير الشهري الشامل للتطورات الأمنية والدفاعية والجيوسياسية",
        "date": date_tag, "period_start": first.isoformat(), "period_end": last.isoformat(),
        "region": "تقدير استراتيجي شامل — تونس وشمال إفريقيا وإفريقيا والعالم",
        "summary": summary, "coverage_note": coverage,
        "sections": sections,
        "sources": list(source_map.values())[:100], "news_items_count": len(news),
        "path": relative_path
    }
    save_json(ARCHIVE / relative_path, card)
    add_to_index(card)
    print(f"Published monthly assessment: {title}; news={len(news)}; sources={len(card['sources'])}; path={relative_path}")


if __name__ == "__main__":
    main()
