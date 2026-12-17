"""News desk: breaking news -> ready-to-review TikTok draft packs.

One command: python newsdesk.py
Output: packs/YYYY-MM-DD/roundup.mp4 (one rapid-fire video of all stories)
plus roundup.md (script + caption) and per-story NN-slug/{script.md,
sources.md} for the posting captions and the sourcing trail.

Hard rules baked in:
- A story is used only when >= 2 independent outlets carry it.
- Scripts attribute details to the outlet that reported them.
- Every script carries a developing-story disclaimer and a sources outro.
- No outlet logos/branding; the channel brand is "The Daily Brief".
- Never posts anywhere, never copies outlet text verbatim into the video
  beyond short attributed headline/summary lines.
"""
import datetime
import email.utils
import html
import json
import math
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
import wave
import xml.etree.ElementTree as ET

BRAND = "THE DAILY BRIEF"
BRAND_COLOR = "0x8fb4ff"
MAX_STORIES = 6
# links already used in earlier roundups (news_post.py fills this from
# output/); a story citing any of them is skipped so posts don't repeat
POSTED_LINKS = set()
MIN_STORIES_OUTLETS = 2
PER_STORY_VIDEOS = False  # the daily roundup is the product; flip for singles

# Outlets with public RSS whose terms do not forbid automated reading.
# BBC and Al Jazeera deliberately excluded (terms forbid; see RUNBOOK.md).
FEEDS = {
    "The Guardian": "https://www.theguardian.com/world/rss",
    "NPR": "https://feeds.npr.org/1001/rss.xml",
    "Sky News": "https://feeds.skynews.com/feeds/rss/world.xml",
    "DW": "https://rss.dw.com/rdf/rss-en-all",
    "France 24": "https://www.france24.com/en/rss",
    "ABC News (Australia)": "https://www.abc.net.au/news/feed/51120/rss.xml",
    "CBS News": "https://www.cbsnews.com/latest/rss/world",
}

STOP = set("""a an and are as at be been by for from has have he her his in is it
its more new news of on or over say says said she that the their they this to
up was were will with after amid what who why how under could would us ap
""".split())


# ---------- topics & countries ----------

# topic -> (keywords, gradient c0, gradient c1, map accent RGB)
TOPICS = {
    "conflict": (("war", "military", "strike", "strikes", "attack", "attacks",
                  "troops", "missile", "drone", "killed", "ceasefire", "army",
                  "airstrike", "invasion", "offensive", "rebels", "hostage",
                  "shelling", "coalition forces", "defence", "defense"),
                 "0x1c0f12", "0x55121e", (190, 84, 84)),
    "election": (("election", "vote", "votes", "voters", "ballot", "polls",
                  "coalition", "parliament", "president", "prime minister",
                  "government", "far-right", "opposition"),
                 "0x120f1f", "0x2d1d55", (150, 120, 220)),
    "economy": (("economy", "economic", "inflation", "tariff", "tariffs",
                 "trade", "oil", "gas", "sanctions", "market", "currency",
                 "drilling", "exports"),
                "0x0f1c16", "0x14503a", (84, 180, 136)),
    "disaster": (("earthquake", "flood", "floods", "hurricane", "wildfire",
                  "typhoon", "eruption", "tsunami", "storm", "landslide",
                  "cyclone"),
                 "0x1c160f", "0x6e4a12", (220, 160, 80)),
}
DEFAULT_TOPIC = ("world", "0x0b1220", "0x1d3a6e", (100, 140, 210))

# ---------- tech niche (second channel: technology advances) ----------

# Vetted 2026-11-29 (see RUNBOOK terms table). The Verge (Atom-only feed),
# MIT Tech Review and New Scientist excluded: terms/format.
# TechCrunch + Engadget feed terms require attribution + a link back - the
# cards and caption source links satisfy that.
TECH_FEEDS = {
    "TechCrunch": "https://techcrunch.com/feed/",
    "Engadget": "https://www.engadget.com/rss.xml",
    "Ars Technica": "https://feeds.arstechnica.com/arstechnica/index",
    "Wired": "https://www.wired.com/feed/rss",
    "The Register": "https://www.theregister.com/headlines.atom",  # RSS really
    "IEEE Spectrum": "https://spectrum.ieee.org/feeds/feed.rss",
    "Space.com": "https://www.space.com/feeds/all",
}

TECH_TOPICS = {
    "ai": (("ai", "artificial intelligence", "openai", "anthropic", "chatbot",
            "llm", "machine learning", "neural", "deepmind", "model"),
           "0x140f1f", "0x3a1d6e", (160, 120, 230)),
    "chips": (("chip", "chips", "semiconductor", "nvidia", "tsmc", "intel",
               "processor", "gpu", "foundry", "wafer"),
              "0x0f141c", "0x1d4a6e", (90, 170, 220)),
    "space": (("space", "nasa", "spacex", "rocket", "satellite", "orbit",
               "moon", "mars", "launch", "telescope", "astronaut"),
              "0x0a0a14", "0x241a4a", (170, 150, 240)),
    "robotics": (("robot", "robots", "robotic", "humanoid", "drone",
                  "autonomous", "self-driving", "automation"),
                 "0x0f1a16", "0x14553f", (90, 210, 160)),
}
TECH_DEFAULT = ("tech", "0x0a1414", "0x115043", (80, 220, 180))

NICHE = "news"
WORLD_FIRST = True  # world-affairs stories first, others only as filler
CAPTION_PREFIX = "Today in world news: "
HASHTAGS = "#news #breakingnews #worldnews #dailybrief"
PACK_SUFFIX = ""  # keeps the two niches' packs/ dirs apart
SKIP_TITLE = None  # regex; items whose title matches are dropped at ingest

# every tech outlet runs these, so they 2-outlet-"confirm" - not advances
TECH_SKIP = re.compile(r"\b(deals?|sales?|discounts?|coupons?|black friday|"
                       r"cyber monday|gift guide|promo codes?)\b", re.I)

NICHES = {
    "news": {"brand": "THE DAILY BRIEF", "brand_color": "0x8fb4ff",
             "feeds": FEEDS, "topics": TOPICS, "default_topic": DEFAULT_TOPIC,
             "world_first": True, "pack_suffix": "", "skip_title": None,
             "caption_prefix": CAPTION_PREFIX, "hashtags": HASHTAGS},
    "tech": {"brand": "TECH BRIEF", "brand_color": "0x7fe6c3",
             "feeds": TECH_FEEDS, "topics": TECH_TOPICS,
             "default_topic": TECH_DEFAULT,
             "world_first": False, "pack_suffix": "-tech",
             "skip_title": TECH_SKIP,
             "caption_prefix": "Today in tech: ",
             "hashtags": "#tech #technews #ai #technology"},
}


def set_niche(name):
    """Switch every niche-dependent global (news is the module default)."""
    global NICHE, BRAND, BRAND_COLOR, FEEDS, TOPICS, DEFAULT_TOPIC
    global WORLD_FIRST, CAPTION_PREFIX, HASHTAGS, PACK_SUFFIX, SKIP_TITLE
    p = NICHES[name]
    SKIP_TITLE = p["skip_title"]
    NICHE = name
    BRAND, BRAND_COLOR = p["brand"], p["brand_color"]
    FEEDS, TOPICS, DEFAULT_TOPIC = p["feeds"], p["topics"], p["default_topic"]
    WORLD_FIRST, CAPTION_PREFIX, HASHTAGS = (
        p["world_first"], p["caption_prefix"], p["hashtags"])
    PACK_SUFFIX = p["pack_suffix"]

# words that mark a story as the channel's beat even without a country name
GEO_WORDS = TOPICS["conflict"][0] + ("nato", "united nations", "geopolit",
                                     "sanctions", "border", "summit", "treaty",
                                     "diplomat", "military", "navy")

ALIASES = {
    "u.s.": "United States of America", "us": "United States of America",
    "usa": "United States of America", "american": "United States of America",
    "uk": "United Kingdom", "britain": "United Kingdom",
    "british": "United Kingdom", "russian": "Russia", "ukrainian": "Ukraine",
    "israeli": "Israel", "gaza": "Palestine", "west bank": "Palestine",
    "palestinian": "Palestine", "iranian": "Iran", "saudi": "Saudi Arabia",
    "houthi": "Yemen", "houthis": "Yemen", "yemeni": "Yemen",
    "chinese": "China", "taiwanese": "Taiwan", "korean": "South Korea",
    "falklands": "Falkland Islands", "falkland": "Falkland Islands",
    "french": "France", "german": "Germany", "spanish": "Spain",
    "indian": "India", "pakistani": "Pakistan", "turkish": "Turkey",
    "syrian": "Syria", "sudanese": "Sudan", "venezuelan": "Venezuela",
}

GEOJSON = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "data", "ne_110m_countries.geojson")
_features = None


def features():
    global _features
    if _features is None:
        with open(GEOJSON, encoding="utf-8") as f:
            _features = json.load(f)["features"]
    return _features


def classify_topic(text):
    """Return (name, c0, c1, accent) for the best-matching topic."""
    low = text.lower()
    best, hits = DEFAULT_TOPIC, 0
    for name, (words, c0, c1, accent) in TOPICS.items():
        # whole words only: short keywords like "ai" must not match "said"
        n = sum(len(re.findall(rf"\b{re.escape(w)}\b", low)) for w in words)
        if n > hits:
            best, hits = (name, c0, c1, accent), n
    return best


def country_names():
    out = {}
    for f in features():
        p = f["properties"]
        for key in ("NAME_EN", "NAME", "ADMIN"):
            if p.get(key):
                out[p[key].lower()] = p["ADMIN"]
    out.update(ALIASES)
    return out


def detect_country(text):
    """Return the ADMIN name of the first country mentioned, or None."""
    low = " " + re.sub(r"[^a-z0-9.]+", " ", text.lower()) + " "
    hits = []
    for name, admin in country_names().items():
        i = low.find(f" {name} ")
        if i >= 0:
            hits.append((i, -len(name), admin))
    return min(hits)[2] if hits else None


def is_world_story(story):
    text = " ".join(i["title"] + " " + i["desc"] for i in story)
    return detect_country(text) is not None or \
        any(w in text.lower() for w in GEO_WORDS)


MAP_W, MAP_H = 1296, 2304  # 1.2x canvas, headroom for the zoom


def render_map(admin, out_png, accent):
    """Dim world map centred on the country, its shape in the topic accent.
    Data: Natural Earth 110m (public domain)."""
    from PIL import Image, ImageDraw
    target = next(f for f in features() if f["properties"]["ADMIN"] == admin)
    geom = target["geometry"]
    polys = geom["coordinates"] if geom["type"] == "MultiPolygon" \
        else [geom["coordinates"]]
    # shortcut: bbox of the largest outer ring only - avoids the antimeridian
    # blowing up Russia/Fiji/US views; revisit if small islands look wrong
    ring = max((p[0] for p in polys), key=len)
    lons = [pt[0] for pt in ring]
    lats = [pt[1] for pt in ring]
    clon, clat = (min(lons) + max(lons)) / 2, (min(lats) + max(lats)) / 2
    kx = max(0.2, math.cos(math.radians(clat)))
    vw = max(6.0, (max(lons) - min(lons)) * 1.6) * kx
    vh = max(6.0, (max(lats) - min(lats)) * 1.6)
    scale = max(MAP_W / vw, MAP_H / vh)

    def px(pt):
        return (MAP_W / 2 + (pt[0] - clon) * kx * scale,
                MAP_H / 2 - (pt[1] - clat) * scale)

    img = Image.new("RGB", (MAP_W, MAP_H), (7, 11, 18))  # ocean
    draw = ImageDraw.Draw(img)
    dim_accent = tuple(int(c * 0.45) for c in accent)
    for f in features():
        g = f["geometry"]
        ps = g["coordinates"] if g["type"] == "MultiPolygon" \
            else [g["coordinates"]]
        here = f["properties"]["ADMIN"] == admin
        fill = dim_accent if here else (24, 30, 42)
        for p in ps:
            pts = [px(pt) for pt in p[0]]  # shortcut: holes ignored at 110m
            if len(pts) >= 3:
                draw.polygon(pts, fill=fill, outline=(45, 55, 72))
    img.save(out_png)


def fetch(url, timeout=20):
    req = urllib.request.Request(
        url, headers={"User-Agent": "news-desk-rss-reader/1.0 (personal project)"})
    return urllib.request.urlopen(req, timeout=timeout).read()


def strip_html(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(s or ""))).strip()


# ---------- story photo (real file photo of the story's subject) ----------
# A real Wikimedia Commons photo of the main person/organisation/thing - never
# AI imagery, never a photo claimed to show the event itself (labelled "File
# photo"). Subjects first, then a photo of the place (city/region; country
# lead images are flags = svg = rejected). Nothing found -> the map stays.
PHOTO_LABELS = ("PERSON", "ORG", "PRODUCT", "FAC", "EVENT", "WORK_OF_ART",
                "GPE", "LOC")
PHOTO_LICENSES = re.compile(r"^(CC BY(-SA)? [\d.]+|CC0|Public domain|PD)", re.I)
_NLP = []


def photo_entities(ents, limit=5):
    """Candidate subjects from spaCy (text, label) pairs, best first: by
    PHOTO_LABELS order, first mention wins within a label, no repeats."""
    # never an outlet (its photo/logo would be outlet branding)
    outlets = {o.lower() for n in NICHES.values() for o in n["feeds"]}
    ranked = sorted((PHOTO_LABELS.index(l), i, t.strip())
                    for i, (t, l) in enumerate(ents)
                    if l in PHOTO_LABELS and len(t.strip()) > 2
                    and not any(o in t.lower() or t.lower().removeprefix("the ")
                                in o for o in outlets))
    out = []
    for _, _, t in ranked:
        if t.lower() not in {o.lower() for o in out}:
            out.append(t)
    return out[:limit]


def photo_license_ok(short_name):
    return bool(PHOTO_LICENSES.match(short_name or ""))


def _wm_fetch(url, timeout=30):
    """Wikimedia GET that rides out its burst rate limit (HTTP 429)."""
    import time
    import urllib.error
    for wait in (2, 6, 15, None):
        try:
            return fetch(url, timeout=timeout)
        except urllib.error.HTTPError as e:
            if e.code != 429 or wait is None:
                raise
            time.sleep(int(e.headers.get("Retry-After") or wait))


def _wiki(api, **params):
    q = urllib.parse.urlencode({"format": "json", "formatversion": 2, **params})
    return json.loads(_wm_fetch(f"{api}?{q}"))


def find_photo(text, extra=""):
    """(image_url, credit) for the story's subject from Wikimedia Commons, or
    None. Needs spaCy + en_core_web_sm (installed with kokoro)."""
    if not _NLP:
        import spacy
        _NLP.append(spacy.load("en_core_web_sm"))
    ents = [(e.text, e.label_) for e in _NLP[0](text).ents]
    # outlet summaries add people only: a passing "Covid" there once put a
    # virus diagram behind a story about the world's oldest person
    ents += [(e.text, e.label_) for e in _NLP[0](extra).ents
             if e.label_ == "PERSON"]
    for ent in photo_entities(ents):
        found = _commons_photo(ent)
        if found:
            return found
    q = topic_query(text)
    return _commons_search(q) if q else None


# Generic "file photo" by story keyword when no named subject has a photo.
# Neutral scene-setters only - never accident/violence/war imagery, which a
# viewer could take for footage of this event.
TOPIC_PHOTOS = [
    (r"subway|metro|underground", "subway train"),
    (r"prison|jail|inmate|escape", "prison fence"),
    (r"court|indict|trial|judge|sentenc|charged|lawsuit", "courthouse"),
    (r"hospital|ebola|virus|malaria|disease|outbreak|vaccine",
     "hospital corridor"),
    (r"election|vote|ballot|polls?\b|referendum", "ballot box"),
    (r"parliament|minister|government|senate|congress", "parliament building"),
    (r"police|arrest|murder|killed|shooting|stabbing", "police car"),
    (r"cliff|mountains?", "mountain road"),
    (r"flight|plane|airline|airport", "airliner"),
    (r"wildfire|bushfire", "bushfire smoke"),
    (r"flood|storm|hurricane|cyclone", "storm clouds"),
    (r"\bai\b|artificial intelligence|chatbot", "data center"),
    (r"chip|semiconductor|nvidia", "silicon wafer"),
    (r"rocket|spacecraft|nasa|orbit|satellite", "rocket launch"),
    (r"robot", "industrial robot"),
]


def topic_query(text):
    """First TOPIC_PHOTOS search term whose keyword appears, else None."""
    low = text.lower()
    for pat, q in TOPIC_PHOTOS:
        if re.search(rf"\b(?:{pat})", low):
            return q
    return None


def _commons_search(query):
    """First free-licensed, large JPEG photo from a Commons file search."""
    res = _wiki("https://commons.wikimedia.org/w/api.php", action="query",
                generator="search", gsrsearch=f"{query} filetype:bitmap",
                gsrnamespace=6, gsrlimit=10, prop="imageinfo",
                iiprop="url|extmetadata|size", iiurlheight=MAP_H)
    pages = sorted((res.get("query") or {}).get("pages", []),
                   key=lambda pg: pg.get("index", 99))
    for pg in pages:
        ii = (pg.get("imageinfo") or [None])[0]
        if not ii or not pg["title"].lower().endswith((".jpg", ".jpeg")):
            continue
        if ii.get("width", 0) < 1200:
            continue  # too small to fill a phone screen
        found = _usable(ii)
        if found:
            return found
    return None


def _commons_photo(title):
    # exact title (+redirects) only: a search once matched an unrelated
    # stadium photo for a person with no article
    pages = _wiki("https://en.wikipedia.org/w/api.php", action="query",
                  titles=title, redirects=1,
                  prop="pageimages|pageprops", piprop="name")
    page = (pages.get("query") or {}).get("pages", [{}])[0]
    fname = page.get("pageimage")
    if not fname or "disambiguation" in page.get("pageprops", {}):
        return None
    if not fname.lower().endswith((".jpg", ".jpeg")):
        return None  # svg/png lead images are flags, logos, maps - not photos
    # only files hosted on Commons (local enwiki files are often fair-use)
    info = _wiki("https://commons.wikimedia.org/w/api.php", action="query",
                 titles=f"File:{fname}", prop="imageinfo",
                 iiprop="url|extmetadata", iiurlheight=MAP_H)
    ii = ((info["query"]["pages"][0].get("imageinfo")) or [None])[0]
    return _usable(ii)


def _usable(ii):
    """(url, credit) for a Commons imageinfo dict with a free license."""
    if not ii:
        return None
    meta = ii.get("extmetadata", {})
    lic = meta.get("LicenseShortName", {}).get("value", "")
    if not photo_license_ok(lic):
        return None
    artist = strip_html(meta.get("Artist", {}).get("value", ""))
    artist = (artist[:27] + "...") if len(artist) > 30 else (artist or "Unknown")
    return ii.get("thumburl") or ii["url"], \
        f"File photo: {artist} / Wikimedia Commons, {lic}"


def render_photo(url, out_png):
    """Cover-crop to the background canvas, darkened so the cards read."""
    from PIL import Image, ImageEnhance, ImageOps
    import io
    img = Image.open(io.BytesIO(_wm_fetch(url))).convert("RGB")
    img = ImageOps.fit(img, (MAP_W, MAP_H), Image.LANCZOS)
    img = ImageEnhance.Color(ImageEnhance.Brightness(img).enhance(0.72))         .enhance(1.15)
    # top/bottom shade for the cards; the middle of the photo stays visible
    shade = Image.new("L", (1, MAP_H))
    for y in range(MAP_H):
        f = y / MAP_H
        shade.putpixel((0, y), int(255 * (0.55 if f < 0.12 else
                                          0.25 if f < 0.55 else
                                          0.25 + 0.6 * (f - 0.55) / 0.45)))
    black = Image.new("RGB", img.size, (0, 0, 0))
    Image.composite(black, img, shade.resize(img.size)).save(out_png)


def parse_rss(data, outlet):
    """Return list of dicts {outlet,title,link,desc,date} from RSS/RDF bytes."""
    root = ET.fromstring(data)
    items = []
    for item in root.iter():
        if not item.tag.endswith("item"):
            continue
        d = {"outlet": outlet, "title": "", "link": "", "desc": "", "date": ""}
        for ch in item:
            tag = ch.tag.split("}")[-1]
            if tag == "title":
                d["title"] = strip_html("".join(ch.itertext()))
            elif tag == "link":
                d["link"] = (ch.text or "").strip()
            elif tag == "description":
                d["desc"] = strip_html("".join(ch.itertext()))
            elif tag in ("pubDate", "date"):
                d["date"] = (ch.text or "").strip()
        if d["title"] and d["link"]:
            items.append(d)
    return items


# A 12-day-old feed item once clustered with a fresh one about the same
# people and its OLD headline was elected - broadcasting stale news as
# today's. Freshness is the lever, not confirmation count.
MAX_AGE_HOURS = 36


def entry_age_hours(date_str, now=None):
    """Hours since the entry's own pubDate (RFC 822 or ISO); None if
    missing/unparseable."""
    if not date_str:
        return None
    try:
        d = email.utils.parsedate_to_datetime(date_str)
    except (TypeError, ValueError):
        try:
            d = datetime.datetime.fromisoformat(date_str.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=datetime.timezone.utc)
    now = now or datetime.datetime.now(datetime.timezone.utc)
    return (now - d).total_seconds() / 3600


def fresh_items(items, now=None):
    """Drop entries older than MAX_AGE_HOURS. Undated entries stay (they
    still count toward 2-outlet confirmation) but are flagged so they
    never provide a cluster's headline or fact."""
    out = []
    for it in items:
        age = entry_age_hours(it["date"], now)
        if age is not None and age > MAX_AGE_HOURS:
            continue
        it["undated"] = age is None
        out.append(it)
    return out


def sig_tokens(title):
    toks = re.findall(r"[a-z0-9']+", title.lower())
    keep = {t for t in toks if (len(t) >= 3 or t.isdigit()) and t not in STOP}
    # light plural stem so "votes"/"vote", "strikes"/"strike" match
    return {t[:-1] if len(t) > 3 and t.endswith("s") else t for t in keep}


def is_match(ta, tb):
    inter = ta & tb
    return len(inter) >= 3 or (len(inter) >= 2 and min(len(ta), len(tb)) <= 4)


def cluster(items):
    """Greedy cluster by headline token overlap. Returns list of item-lists."""
    clusters = []
    for it in items:
        toks = sig_tokens(it["title"])
        it["_toks"] = toks
        placed = False
        for cl in clusters:
            # match against the seed only: chaining via later members pulls
            # unrelated stories into one cluster
            if is_match(toks, cl[0]["_toks"]):
                cl.append(it)
                placed = True
                break
        if not placed:
            clusters.append([it])
    return clusters


def story_key(story):
    """(country, topic) - same-event-different-headline stories collide here."""
    text = " ".join(i["title"] + " " + i["desc"] for i in story)
    return (detect_country(text), classify_topic(text)[0])


def pick_stories(clusters, max_stories=MAX_STORIES):
    """2+ outlet clusters only; world affairs (countries/conflict/geopolitics)
    first, other stories only as fillers when the day is thin (< 4). Two
    picks about the same country + topic count as one event: keep the
    better-sourced one (clusters are sorted by outlet count)."""
    multi = [c for c in clusters
             if len({i["outlet"] for i in c}) >= MIN_STORIES_OUTLETS
             and any(not i.get("undated") for i in c)]  # dated headline exists
    multi.sort(key=lambda c: -len({i["outlet"] for i in c}))
    world = [c for c in multi if is_world_story(c)] if WORLD_FIRST else multi
    picked, seen = [], set()

    def take(cands, limit):
        for c in cands:
            if len(picked) >= limit:
                return
            k = story_key(c)
            if k[0] is not None:  # no country -> too vague to dedupe on
                if k in seen:
                    continue
                seen.add(k)
            picked.append(c)

    take(world, max_stories)
    if len(picked) < 4:
        take([c for c in multi if c not in picked], 4)
    return picked


# periods that are abbreviations, not sentence ends ("two U.S. officials")
ABBR = re.compile(r"\b(U\.S|U\.K|U\.N|E\.U|Dr|Mr|Mrs|Ms|Gen|Sen|Gov|Lt|Col"
                  r"|Maj|St|Jr|Sr|vs)\.$")


def first_sentence(text, max_words=32):
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    s = parts[0] if text.strip() else ""
    for nxt in parts[1:]:  # re-join splits made inside an abbreviation
        if not ABBR.search(s):
            break
        s += " " + nxt
    words = s.split()
    if len(words) > max_words:
        s = " ".join(words[:max_words]) + "..."
    return s


def build_script(story):
    """Return (spoken_text, caption, hashtags, outlets, items_used)."""
    # one item per outlet, shortest headline first as the hook
    by_outlet = {}
    for it in story:
        by_outlet.setdefault(it["outlet"], it)
    items = sorted(by_outlet.values(),  # undated entries never headline
                   key=lambda i: (i.get("undated", False), len(i["title"])))
    hook = items[0]["title"].rstrip(".")
    outlets = [i["outlet"] for i in items]
    a, b = items[0], items[1]
    lines = [
        f"{hook}.",
        f"That's being reported by both {a['outlet']} and {b['outlet']}.",
    ]
    for it in (a, b):
        if it.get("undated"):
            continue  # facts only from entries of known freshness
        s = first_sentence(it["desc"])
        # skip junk descriptions (video captions like "The scene of the attack.")
        if len(s.split()) >= 6 and sig_tokens(s) != sig_tokens(it["title"]):
            lines.append(f"According to {it['outlet']}: {s}")
        if sum(len(l.split()) for l in lines) > 80:
            break
    lines.append("This story is still developing, so details may change.")
    lines.append(f"Sources for this video: {a['outlet']} and {b['outlet']}. "
                 "Full links in the description.")
    spoken = "\n\n".join(lines)
    caption = f"{hook} — what we know so far, from {a['outlet']} and {b['outlet']}."
    return spoken, caption, HASHTAGS, outlets, items


# facts with numbers, casualties or contested claims keep spoken attribution
CONTESTED = ("killed", "dead", "death", "injured", "wounded", "casualt",
             "claim", "alleg", "accus", "denie", "denied", "disputed")


def needs_attribution(s):
    low = s.lower()
    return any(ch.isdigit() for ch in s) or any(w in low for w in CONTESTED)


def clean_fact(s):
    """Normalise curly quotes and strip broadcast furniture prefixes."""
    s = (s.replace("‘", "'").replace("’", "'")
          .replace("“", '"').replace("”", '"'))
    return re.sub(r"^(LIVE|WATCH|VIDEO|BREAKING)[:\s]+", "", s,
                  flags=re.I).strip()


# crude verb test: a noun-pile fragment ("The X Institute of Y Centre.")
# has no lowercase verb-ish token; real news sentences nearly always do
VERB_HINTS = {"is", "are", "was", "were", "be", "been", "being", "has",
              "have", "had", "will", "would", "can", "could", "may",
              "might", "must", "said", "say", "hit", "went", "came",
              "took", "made", "fell", "rose", "won", "left", "got", "set",
              "put", "held", "found", "met", "led", "sent", "told", "saw",
              "grew", "broke", "struck", "began", "kept", "drew", "sold"}


def good_fact(s):
    """A complete, speakable, self-contained sentence for the narration."""
    words = s.split()
    if not 6 <= len(words) <= 30:
        return False
    if not (s[:1].isupper() or s[:1].isdigit()):
        return False  # lowercase start = mid-sentence continuation
    tail = s.rstrip("'\"").rstrip()
    if s.endswith("...") or tail[-1:] not in ".!?":
        return False  # truncated or never finished
    # shortcut: also rejects valid sentences that genuinely end in "the
    # U.S." - over-rejecting falls back to the next outlet, never garbage
    if ABBR.search(tail):
        return False  # source text truncated at an abbreviation
    low = re.findall(r"\b[a-z]+\b", s)  # originally-lowercase words only
    if not any(t in VERB_HINTS or (len(t) > 3 and t.endswith(("ed", "ing", "s")))
               for t in low):
        return False  # no verb-ish word = noun fragment, unspeakable
    toks = set(re.findall(r"[a-z]+", s.lower()))
    return not toks & {"live", "watch", "video"}  # TV-page blurbs


def build_roundup(stories):
    """Roundup narration: straight into headline 1, one key fact per story,
    spoken attribution only for numbers/casualties/contested claims (the
    story card always shows its outlets). Returns
    (segments, trailer, caption, hashtags, all_outlets)."""
    segs, all_outlets, heads = [], [], []
    for story in stories:
        by_outlet = {}
        for it in story:
            by_outlet.setdefault(it["outlet"], it)
        items = sorted(by_outlet.values(),  # undated entries never headline
                       key=lambda i: (i.get("undated", False),
                                      len(i["title"])))
        head = items[0]["title"].rstrip(".")
        heads.append(head)
        fact = ""  # headline-only segment when no outlet has a clean sentence
        for it in items:
            if it.get("undated"):
                continue  # facts only from entries of known freshness
            s = clean_fact(first_sentence(it["desc"]))
            if sig_tokens(s) == sig_tokens(it["title"]) or not good_fact(s):
                continue
            fact = f"According to {it['outlet']}: {s}" \
                if needs_attribution(s) else s
            break
        stop = "" if head.endswith(("?", "!")) else "."
        spoken = f"{head}{stop}" + (f" {fact}" if fact else "")
        outlets = [i["outlet"] for i in items]
        for o in outlets:
            if o not in all_outlets:
                all_outlets.append(o)
        segs.append({"spoken": spoken, "head": head, "fact": fact,
                     "outlets": outlets, "items": items})
    trailer = ("These stories are still developing, so details may change. "
               f"Sources: {', '.join(all_outlets)}. "
               "Full links in the description.")
    caption = CAPTION_PREFIX + " • ".join(heads) + "."
    return segs, trailer, caption, HASHTAGS, all_outlets


def write_roundup_files(pack, full_spoken, caption, hashtags, segs, checked_at):
    with open(os.path.join(pack, "roundup.md"), "w", encoding="utf-8") as f:
        f.write(f"# Roundup script\n\nChecked: {checked_at}\n\n{full_spoken}"
                f"\n\n## Caption\n\n{caption}\n\n{hashtags}"
                "\n\n## Source URLs\n\n")
        for seg in segs:
            for it in seg["items"]:
                f.write(f"- {it['outlet']}: {it['link']}\n")


def slugify(s, n=40):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:n]


def write_story_files(d, spoken, caption, hashtags, items, checked_at):
    with open(os.path.join(d, "script.md"), "w", encoding="utf-8") as f:
        f.write(f"# Script\n\n{spoken}\n\n## Caption\n\n{caption}\n\n"
                f"{hashtags}\n\n## Source URLs\n\n")
        for it in items:
            f.write(f"- {it['outlet']}: {it['link']}\n")
    with open(os.path.join(d, "sources.md"), "w", encoding="utf-8") as f:
        f.write(f"# Sources\n\nChecked: {checked_at}\n\n")
        for it in items:
            f.write(f"- **{it['outlet']}** — \"{it['title']}\" ({it['date']})\n"
                    f"  {it['link']}\n")


# ---------- audio / video ----------

# All voice settings in one place.
VOICE = {
    # "auto": ElevenLabs if a key is found, else Kokoro (free, local),
    # else SAPI on Windows. Also accepts "elevenlabs" | "kokoro" | "sapi".
    "engine": "auto",
    # Kokoro voice (free fallback; None disables). Owner picked am_puck
    # from 10 samples (2026-12-07); best-rated: af_heart, am_fenrir.
    "kokoro_voice": "am_puck",
    "kokoro_speed": 1.25,  # owner: Puck reads too slowly at 1.0
    # The id is used directly; set it to None to resolve the name via the
    # voices endpoint instead (the voice must be in the account's My Voices).
    "elevenlabs_voice_name": "Chris Brift",
    "elevenlabs_voice_id": "UEKYgullGqaF0keqT8Bu",  # Chris Brift (RUNBOOK)
    "elevenlabs_model": "eleven_flash_v2_5",
    # matches the owner's sample (style 50 / similarity 75)
    "elevenlabs_voice_settings": {"style": 0.5, "similarity_boost": 0.75},
    "sapi_voice": "Microsoft David Desktop",
    # Creator plan 121k credits at 0.5 credits/char (flash) = 242k chars
    "monthly_char_budget": 240_000,  # warn when a run would pass this
}

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SECRETS_FILE = os.path.join(BASE_DIR, "secrets.local.json")
USAGE_FILE = os.path.join(BASE_DIR, "usage.json")


def api_key():
    """ELEVENLABS_API_KEY env var, else secrets.local.json. Never log it."""
    k = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    if not k and os.path.exists(SECRETS_FILE):
        with open(SECRETS_FILE, encoding="utf-8") as f:
            k = (json.load(f).get("elevenlabs_api_key") or "").strip()
    return k or None


_VOICE_ID_CACHE = {}  # name -> id, so a 6-story run looks the name up once


def resolve_voice_id(key):
    """Configured voice id, else resolve the voice name via /v1/voices."""
    if VOICE["elevenlabs_voice_id"]:
        return VOICE["elevenlabs_voice_id"]
    name = VOICE["elevenlabs_voice_name"]
    if name in _VOICE_ID_CACHE:
        return _VOICE_ID_CACHE[name]
    req = urllib.request.Request("https://api.elevenlabs.io/v1/voices",
                                 headers={"xi-api-key": key})
    with urllib.request.urlopen(req, timeout=30) as r:
        voices = json.load(r)["voices"]
    for v in voices:
        if v.get("name", "").strip().lower() == name.strip().lower():
            _VOICE_ID_CACHE[name] = v["voice_id"]
            return v["voice_id"]
    raise LookupError(
        f"voice '{name}' is not in this account's voices - add it to "
        "My Voices at elevenlabs.io (or set elevenlabs_voice_id)")


def elevenlabs_tts(text, mp3_path, key, voice_id):
    url = "https://api.elevenlabs.io/v1/text-to-speech/" + voice_id
    body = json.dumps({"text": text,
                       "model_id": VOICE["elevenlabs_model"],
                       "voice_settings": VOICE["elevenlabs_voice_settings"],
                       }).encode()
    req = urllib.request.Request(url, data=body, headers={
        "xi-api-key": key, "Content-Type": "application/json",
        "Accept": "audio/mpeg"})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = r.read()
    with open(mp3_path, "wb") as f:
        f.write(data)


def track_usage(chars, usage_file=None):
    """Add chars to this month's total in usage.json; return the new total."""
    path = usage_file or USAGE_FILE
    data = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    month = datetime.date.today().strftime("%Y-%m")
    data[month] = data.get(month, 0) + chars
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    return data[month]


def require_elevenlabs():
    """NEWSDESK_REQUIRE_ELEVENLABS=1 forces ElevenLabs: no fallback at all."""
    return os.environ.get("NEWSDESK_REQUIRE_ELEVENLABS") == "1"


_KOKORO = {}  # lang_code -> pipeline, loaded once per run


def kokoro_tts(text, wav_path, voice):
    """Free local neural TTS (Kokoro-82M, Apache-2.0, commercial OK).
    The model is fetched from Hugging Face on first use and cached."""
    from kokoro import KPipeline
    import numpy as np
    import soundfile as sf
    lang = voice[0]  # 'b' -> British English, 'a' -> American
    if lang not in _KOKORO:
        _KOKORO[lang] = KPipeline(lang_code=lang)
    audio = [a for _, _, a in _KOKORO[lang](
        text, voice=voice, speed=VOICE.get("kokoro_speed", 1.0))]
    sf.write(wav_path, np.concatenate(audio), 24000)


def synth_voice(text, d):
    """Return path to the story's voiceover audio. ElevenLabs when configured
    and a key exists (cached as voice.mp3 so re-renders don't re-spend quota);
    SAPI otherwise. Never raises just because the key/quota is gone -
    except when require_elevenlabs() says a fallback must fail the build."""
    mp3 = os.path.join(d, "voice.mp3")
    if os.path.exists(mp3):
        print("  voice.mp3 cached, skipping TTS")
        return mp3
    key = api_key()
    if VOICE["engine"] in ("auto", "elevenlabs") and key:
        try:
            voice_id = resolve_voice_id(key)
            total = track_usage(0)  # read current total without adding
            if total + len(text) > VOICE["monthly_char_budget"]:
                print(f"  WARNING: ElevenLabs usage {total}+{len(text)} chars "
                      f"would pass budget {VOICE['monthly_char_budget']}")
            elevenlabs_tts(text, mp3, key, voice_id)
            total = track_usage(len(text))
            print(f"  ElevenLabs TTS ok ({len(text)} chars, "
                  f"{total} this month)")
            return mp3
        except Exception as e:
            # never print the key; e for an HTTP error carries no body here
            print(f"  ElevenLabs TTS failed ({type(e).__name__}: {e}), "
                  "falling back to SAPI")
            if getattr(e, "code", None) in (401, 402, 403):
                print("  hint: this voice may require a paid ElevenLabs plan "
                      "(professional voices need a paid slot), or it must be "
                      "added to My Voices on the account")
    elif VOICE["engine"] == "elevenlabs" and not key:
        print("  no ElevenLabs key found, falling back")
    if require_elevenlabs():
        sys.exit("ElevenLabs TTS is required (NEWSDESK_REQUIRE_ELEVENLABS=1)"
                 " but was unavailable - check ELEVENLABS_API_KEY and the "
                 "log above.")
    wav = os.path.join(d, "voice.wav")
    if VOICE["engine"] in ("auto", "kokoro") and VOICE["kokoro_voice"]:
        try:
            kokoro_tts(text, wav, VOICE["kokoro_voice"])
            print(f"  Kokoro TTS ok ({VOICE['kokoro_voice']}, free/local)")
            return wav
        except Exception as e:
            print(f"  Kokoro TTS failed ({type(e).__name__}: {e})")
    # SAPI is robotic: never auto-post it. Windows local builds only.
    if sys.platform != "win32" and \
            os.environ.get("NEWSDESK_REQUIRE_ELEVENLABS") != "0":
        sys.exit("no usable TTS (ElevenLabs and Kokoro both unavailable) - "
                 "failing instead of a robot/silent voice. See log above.")
    tts_to_wav(text, wav, VOICE["sapi_voice"])
    return wav


def tts_to_wav(text, wav_path, voice="Microsoft David Desktop"):
    txt = wav_path + ".txt"
    with open(txt, "w", encoding="utf-8-sig") as f:
        f.write(text.replace("\n\n", ". ").replace("\n", " "))
    ps = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.SelectVoice('{voice}'); $s.Rate = 1; "
        f"$s.SetOutputToWaveFile('{wav_path}'); "
        f"$s.Speak([IO.File]::ReadAllText('{txt}')); $s.Dispose()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    os.remove(txt)


def audio_duration(path):
    if path.endswith(".wav"):
        with wave.open(path) as w:
            return w.getnframes() / w.getframerate()
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", path], capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


def wrap(text, width):
    out, line = [], ""
    for word in text.split():
        if line and len(line) + 1 + len(word) > width:
            out.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    if line:
        out.append(line)
    return "\n".join(out)


FONT = "C\\:/Windows/Fonts/arialbd.ttf" if sys.platform == "win32" \
    else "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def _drawtext(textfile, size, y, start=None, end=None, color="white"):
    s = (f"drawtext=fontfile='{FONT}':textfile='{textfile}':fontsize={size}:"
         f"fontcolor={color}:line_spacing=16:x=(w-text_w)/2:y={y}"
         # ffmpeg 6.1 (ubuntu CI) shaping draws each newline as a tofu box
         ":text_shaping=0")
    if start is not None:
        s += f":enable='between(t,{start},{end})'"
    return s


def build_video(d, spoken_lines, outlets, wav_path, out_path,
                colors=DEFAULT_TOPIC, map_png=None):
    dur = audio_duration(wav_path)
    hook = spoken_lines[0]
    facts = [l for l in spoken_lines if l.startswith("According to")]
    cards = {
        "tc_brand.txt": BRAND,
        "tc_head.txt": wrap(hook, 18),
        "tc_facts.txt": "\n\n".join(wrap(f, 34) for f in facts) or
                        wrap(spoken_lines[1], 34),
        "tc_src.txt": "Sources:\n" + "\n".join(outlets),
    }
    if map_png:
        cards["tc_credit.txt"] = "Map data: Natural Earth (public domain)"
    for name, text in cards.items():
        # newline="\n": drawtext renders a \r as an extra blank line
        with open(os.path.join(d, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    t_src = max(dur - 4.0, 1)
    draws = [
        _drawtext("tc_brand.txt", 40, 120, color=BRAND_COLOR),
        _drawtext("tc_head.txt", 84, 320),
        _drawtext("tc_facts.txt", 42, 900, 2.5, t_src),
        _drawtext("tc_src.txt", 56, 1000, t_src, dur + 1),
    ]
    if map_png:
        draws.append(_drawtext("tc_credit.txt", 26, 1840, color="0x7f8ea8"))
        bg = ["-loop", "1", "-framerate", "30", "-t", f"{dur:.2f}",
              "-i", os.path.basename(map_png)]
        zoom = (f"zoompan=z='1.05+0.00022*on':x='iw/2-(iw/zoom/2)':"
                f"y='ih/2-(ih/zoom/2)':d=1:s=1080x1920:fps=30,")
    else:
        _, c0, c1, _a = colors
        bg = ["-f", "lavfi",
              "-i", f"gradients=s=1080x1920:c0={c0}:c1={c1}:speed=0.01:d={dur:.2f}"]
        zoom = ""
    filters = zoom + ",".join(draws)
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        *bg,
        "-i", os.path.basename(wav_path),
        "-filter_complex", f"[0:v]{filters}[v]",
        "-map", "[v]", "-map", "1:a",
        "-c:v", "libx264", "-crf", "26", "-preset", "veryfast",
        "-r", "30", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-shortest",
        os.path.basename(out_path),
    ]
    subprocess.run(cmd, cwd=d, check=True)
    for name in cards:
        os.remove(os.path.join(d, name))


def seg_times(char_lens, total_dur):
    """Split the narration duration proportionally to character counts.
    shortcut: assumes an even speaking rate; cards can drift ~1s on long
    roundups - re-time per segment if the owner notices."""
    total = sum(char_lens) or 1
    return [total_dur * n / total for n in char_lens]


# ---------- designed cards (PIL layers, animated in ffmpeg) ----------
# Text is drawn with Pillow, not ffmpeg drawtext: identical layout on
# Windows and the ubuntu runner (no tofu boxes, pixel-accurate wrapping).
# TikTok safe area: keep text inside x 60..960 and above y ~1560 (the
# right-hand buttons and the bottom caption cover the rest).
W, H = 1080, 1920
SAFE_X, SAFE_R, SAFE_BOTTOM = 60, 960, 1560
INK = (10, 12, 18)
_FONT_CACHE = {}
FONT_CANDIDATES = {
    "heavy": ["seguibl.ttf", "Roboto-Black.ttf", "DejaVuSans-Bold.ttf"],
    "bold": ["segoeuib.ttf", "Roboto-Bold.ttf", "DejaVuSans-Bold.ttf"],
}


def _font_path(names):
    import glob
    roots = ["C:/Windows/Fonts", "/usr/share/fonts"]
    for name in names:
        for root in roots:
            hits = glob.glob(os.path.join(root, "**", name), recursive=True)
            if hits:
                return hits[0]
    raise FileNotFoundError(f"none of {names} installed")


def card_font(kind, size):
    from PIL import ImageFont
    key = (kind, size)
    if key not in _FONT_CACHE:
        _FONT_CACHE[key] = ImageFont.truetype(
            _font_path(FONT_CANDIDATES[kind]), size)
    return _FONT_CACHE[key]


def wrap_px(text, font, max_w):
    """Greedy word wrap by rendered pixel width."""
    lines, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if line and font.getlength(trial) > max_w:
            lines.append(line)
            line = word
        else:
            line = trial
    return lines + ([line] if line else [])


def _layer():
    from PIL import Image
    return Image.new("RGBA", (W, H), (0, 0, 0, 0))


def _pill(draw, x, y, text, font, fill, ink, pad=(22, 10)):
    """Rounded label; returns its right edge."""
    l, t, r, b = draw.textbbox((0, 0), text, font=font)
    w, h = r - l + 2 * pad[0], b - t + 2 * pad[1]
    draw.rounded_rectangle((x, y, x + w, y + h), radius=h // 2, fill=fill)
    draw.text((x + pad[0] - l, y + pad[1] - t), text, font=font, fill=ink)
    return x + w


def chrome_layer(accent, n, total, ticks, credit):
    """Static frame: brand pill, story counter, progress ticks, credit."""
    from PIL import ImageDraw
    img = _layer()
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, W, 10), fill=(255, 255, 255, 50))  # progress track
    for x in ticks:  # story boundaries on the track
        d.rectangle((x - 3, 0, x + 3, 10), fill=(0, 0, 0, 200))
    date = datetime.date.today().strftime("%d %b").upper()
    right = _pill(d, SAFE_X, 96, BRAND, card_font("heavy", 34),
                  accent + (255,), INK)
    _pill(d, right + 14, 96, date, card_font("bold", 34),
          (255, 255, 255, 40), (255, 255, 255, 230))
    if n is not None:
        f = card_font("heavy", 34)
        label = f"{n}/{total}"
        tw = d.textlength(label, font=f) + 44
        _pill(d, SAFE_R - tw, 96, label, f, (0, 0, 0, 150), (255, 255, 255))
    if credit:
        d.text((SAFE_X, SAFE_BOTTOM + 20), credit,
               font=card_font("bold", 24), fill=(255, 255, 255, 150))
    return img


def head_layer(head, accent, y0=300):
    """Headline as stacked white highlight boxes. Returns (img, bottom)."""
    from PIL import ImageDraw
    img = _layer()
    d = ImageDraw.Draw(img)
    size = 84 if len(head) < 60 else 72
    f = card_font("heavy", size)
    y = y0
    d.rectangle((SAFE_X, y, SAFE_X + 120, y + 10), fill=accent + (255,))
    y += 34
    for line in wrap_px(head, f, SAFE_R - SAFE_X - 40):
        l, t, r, b = d.textbbox((0, 0), line, font=f)
        box = (SAFE_X, y, SAFE_X + (r - l) + 40, y + (b - t) + 34)
        d.rounded_rectangle(box, radius=14, fill=(255, 255, 255, 245))
        d.text((SAFE_X + 20 - l, y + 17 - t), line, font=f, fill=INK)
        y = box[3] + 10
    return img, y


def body_layer(fact, outlets, accent, y0):
    """Fact on a dark glass card + 'Reported by' outlet chips."""
    from PIL import ImageDraw
    img = _layer()
    d = ImageDraw.Draw(img)
    y = y0
    if fact:
        f = card_font("bold", 44)
        lines = wrap_px(fact, f, SAFE_R - SAFE_X - 90)
        lh = 58
        hgt = len(lines) * lh + 60
        d.rounded_rectangle((SAFE_X, y, SAFE_R, y + hgt), radius=22,
                            fill=(8, 10, 16, 200))
        d.rounded_rectangle((SAFE_X, y, SAFE_X + 10, y + hgt), radius=5,
                            fill=accent + (255,))
        for i, line in enumerate(lines):
            d.text((SAFE_X + 48, y + 30 + i * lh), line, font=f,
                   fill=(255, 255, 255))
        y += hgt + 30
    small = card_font("bold", 26)
    d.text((SAFE_X, y), "REPORTED BY", font=small, fill=(255, 255, 255, 170))
    y += 44
    x = SAFE_X
    chip = card_font("bold", 30)
    shown = outlets[:3] + ([f"+{len(outlets) - 3}"] if len(outlets) > 3 else [])
    for name in shown:
        x = _pill(d, x, y, name, chip, (255, 255, 255, 235), INK) + 12
    return img, y + 56


def outro_layer(all_outlets, accent):
    from PIL import ImageDraw
    img = _layer()
    d = ImageDraw.Draw(img)
    f = card_font("heavy", 92)
    y = 560
    for line in wrap_px(BRAND, f, SAFE_R - SAFE_X):
        d.text((SAFE_X, y), line, font=f, fill=(255, 255, 255))
        y += 108
    d.rectangle((SAFE_X, y + 10, SAFE_X + 120, y + 20), fill=accent + (255,))
    y += 70
    d.text((SAFE_X, y), "SOURCES", font=card_font("bold", 30),
           fill=(255, 255, 255, 170))
    y += 54
    chip, x = card_font("bold", 34), SAFE_X
    for name in all_outlets:
        w = d.textlength(name, font=chip) + 44
        if x + w > SAFE_R:
            x, y = SAFE_X, y + 76
        x = _pill(d, x, y, name, chip, (255, 255, 255, 235), INK) + 14
    y += 130
    d.text((SAFE_X, y), "Developing stories - details may change.",
           font=card_font("bold", 34), fill=(255, 255, 255, 200))
    _pill(d, SAFE_X, y + 80, "FOLLOW FOR THE NEXT BRIEF",
          card_font("heavy", 38), accent + (255,), INK, pad=(30, 16))
    return img


def fill_bar(accent):
    from PIL import Image
    return Image.new("RGBA", (W, 10), accent + (255,))


def render_segment(d, dur, layers, colors, bg_png, prog, zoom_in, out_name,
                   body_delay=0.55):
    """One silent segment: background (Ken Burns) + progress fill sliding
    from prog[0] to prog[1] + chrome + headline (slides up, fades in) +
    body (fades in). layers: dict of saved PNG names in d."""
    if bg_png:
        bg = ["-loop", "1", "-framerate", "30", "-t", f"{dur:.2f}",
              "-i", bg_png]
        z = ("min(1.0+0.0007*on,1.15)" if zoom_in
             else "max(1.15-0.0007*on,1.0)")
        zoom = (f"zoompan=z='{z}':x='iw/2-(iw/zoom/2)':"
                "y='ih/2-(ih/zoom/2)':d=1:s=1080x1920:fps=30")
    else:
        _, c0, c1, _a = colors
        bg = ["-f", "lavfi", "-i", f"gradients=s=1080x1920:c0={c0}:c1={c1}"
              f":speed=0.01:d={dur:.2f}"]
        zoom = "null"
    ins = []
    for name in ("fill", "chrome", "head", "body"):
        ins += ["-loop", "1", "-framerate", "30", "-t", f"{dur:.2f}",
                "-i", layers[name]]
    a, b = prog
    graph = (
        f"[0:v]{zoom},format=yuv420p[bg];"
        f"[bg][1:v]overlay=x='-{W}+{W}*({a:.4f}+({b - a:.4f})*t/{dur:.2f})'"
        f":y=0[p];"
        "[p][2:v]overlay=0:0[c];"
        "[3:v]format=rgba,fade=t=in:st=0:d=0.35:alpha=1[h];"
        "[c][h]overlay=x=0:y='50*max(0,1-t/0.35)'[e];"
        f"[4:v]format=rgba,fade=t=in:st={body_delay}:d=0.4:alpha=1[b];"
        "[e][b]overlay=0:0,format=yuv420p[v]")
    cmd = ["ffmpeg", "-y", "-loglevel", "error", *bg, *ins,
           "-filter_complex", graph, "-map", "[v]", "-t", f"{dur:.2f}",
           "-c:v", "libx264", "-crf", "24", "-preset", "veryfast",
           "-r", "30", "-pix_fmt", "yuv420p", out_name]
    subprocess.run(cmd, cwd=d, check=True)


def build_roundup_video(pack, segs, trailer, all_outlets, audio_path,
                        out_path, metas):
    """Concat per-story segments (identical codec settings, so stream copy)
    and mux the single narration track. metas: (colors, bg_png, credit)
    per seg."""
    durs = seg_times([len(s["spoken"]) for s in segs] + [len(trailer)],
                     audio_duration(audio_path))
    durs = [max(x, 2.0) for x in durs]
    total = sum(durs)
    edges = [sum(durs[:i]) / total for i in range(len(durs) + 1)]
    ticks = [int(W * e) for e in edges[1:-1]]
    names, tmp = [], []

    def save(img, name):
        img.save(os.path.join(pack, name))
        tmp.append(name)
        return name

    for n, (seg, (colors, bg_png, credit)) in enumerate(zip(segs, metas)):
        accent = tuple(colors[3])
        # lay out once to measure, then centre the block in the safe area
        _, hb = head_layer(seg["head"], accent, 0)
        _, bb = body_layer(seg["fact"], seg["outlets"], accent, hb + 40)
        top = max(220, (220 + SAFE_BOTTOM - bb) // 2)
        head, bottom = head_layer(seg["head"], accent, top)
        body, _ = body_layer(seg["fact"], seg["outlets"], accent, bottom + 40)
        layers = {
            "fill": save(fill_bar(accent), f"l{n:02d}_fill.png"),
            "chrome": save(chrome_layer(accent, n + 1, len(segs), ticks,
                                        credit if bg_png else None),
                           f"l{n:02d}_chrome.png"),
            "head": save(head, f"l{n:02d}_head.png"),
            "body": save(body, f"l{n:02d}_body.png"),
        }
        name = f"seg{n:02d}.mp4"
        render_segment(pack, durs[n], layers, colors,
                       bg_png,
                       (edges[n], edges[n + 1]), n % 2 == 0, name)
        names.append(name)
    accent = tuple(DEFAULT_TOPIC[3]) if NICHE == "news" else \
        tuple(TECH_DEFAULT[3])
    layers = {
        "fill": save(fill_bar(accent), "lz_fill.png"),
        "chrome": save(chrome_layer(accent, None, len(segs), ticks, None),
                       "lz_chrome.png"),
        "head": save(_layer(), "lz_head.png"),
        "body": save(outro_layer(all_outlets, accent), "lz_body.png"),
    }
    render_segment(pack, durs[-1], layers, DEFAULT_TOPIC, None,
                   (edges[-2], 1.0), True, "seg_z.mp4", body_delay=0)
    names.append("seg_z.mp4")
    with open(os.path.join(pack, "concat.txt"), "w", encoding="utf-8",
              newline="\n") as f:
        for nm in names:
            f.write(f"file '{nm}'\n")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error",
                    "-f", "concat", "-safe", "0", "-i", "concat.txt",
                    "-i", os.path.basename(audio_path),
                    "-map", "0:v", "-map", "1:a", "-c:v", "copy",
                    "-c:a", "aac", "-b:a", "192k", "-shortest",
                    os.path.basename(out_path)], cwd=pack, check=True)
    os.remove(os.path.join(pack, "concat.txt"))
    for nm in names + tmp:
        os.remove(os.path.join(pack, nm))


# ---------- main ----------

KEEP_DAYS = 14


def stale_dirs(names, today, keep_days=KEEP_DAYS):
    """Which date-named dirs are older than keep_days. Accepts plain
    YYYY-MM-DD and suffixed names like YYYY-MM-DD-am / YYYY-MM-DD-tech."""
    out = []
    for n in names:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}(-\w+)*", n):
            continue
        try:
            d = datetime.date.fromisoformat(n[:10])
        except ValueError:
            continue
        if (today - d).days > keep_days:
            out.append(n)
    return out


def prune_packs(packs_dir, today):
    if not os.path.isdir(packs_dir):
        return
    for n in stale_dirs(os.listdir(packs_dir), today):
        shutil.rmtree(os.path.join(packs_dir, n))
        print(f"pruned old pack {n}")

def main():
    base = os.path.dirname(os.path.abspath(__file__))
    today = datetime.date.today().isoformat()
    pack = os.path.join(base, "packs", today + PACK_SUFFIX)
    prune_packs(os.path.join(base, "packs"), datetime.date.today())
    if os.path.isdir(pack):  # stale story dirs from an earlier run today
        shutil.rmtree(pack)
        print(f"cleared existing {today}{PACK_SUFFIX} pack for a fresh build")
    os.makedirs(pack, exist_ok=True)
    checked_at = datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")

    items = []
    for outlet, url in FEEDS.items():
        try:
            items += parse_rss(fetch(url), outlet)
            print(f"ok   {outlet}")
        except Exception as e:
            print(f"FAIL {outlet}: {e}")

    items = fresh_items(items)
    if SKIP_TITLE:
        items = [i for i in items if not SKIP_TITLE.search(i["title"])]
    stories = pick_stories([c for c in cluster(items)
                            if not any(i["link"] in POSTED_LINKS for i in c)])
    if not stories:
        sys.exit("No new story confirmed by 2+ outlets; nothing to build.")

    segs, trailer, caption, hashtags, all_outlets = build_roundup(stories)
    metas = []
    for n, (story, seg) in enumerate(zip(stories, segs), 1):
        spoken, s_caption, s_hashtags, outlets, used = build_script(story)
        d = os.path.join(pack, f"{n:02d}-{slugify(used[0]['title'])}")
        os.makedirs(d, exist_ok=True)
        write_story_files(d, spoken, s_caption, s_hashtags, used, checked_at)
        text = " ".join(i["title"] + " " + i["desc"] for i in used)
        topic = classify_topic(text)
        country = detect_country(text)
        map_png, credit = None, None
        try:  # real file photo of the story's subject first
            found = find_photo(seg["head"] + ". " + seg["fact"],
                               ". ".join(i["desc"] for i in seg["items"]))
            if found:
                map_png = os.path.join(d, "bg_photo.png")
                render_photo(found[0], map_png)
                credit = found[1]
        except Exception as e:
            print(f"photo skipped: {type(e).__name__}: {e}")
            map_png = None
        if not map_png and country:
            map_png = os.path.join(d, "bg_map.png")
            try:
                render_map(country, map_png, topic[3])
                credit = "Map data: Natural Earth (public domain)"
            except Exception as e:
                print(f"map failed for {country}: {e}")
                map_png = None
        metas.append((topic, map_png, credit))
        if PER_STORY_VIDEOS:
            audio = synth_voice(spoken, d)
            build_video(d, spoken.split("\n\n"), outlets[:2], audio,
                        os.path.join(d, "video.mp4"), colors=topic,
                        map_png=map_png)
            if audio.endswith(".wav"):  # mp3 stays as the quota-saving cache
                os.remove(audio)
        print(f"ready {os.path.basename(d)} [{topic[0]}"
              f"{', ' + country if country else ''}"
              f"{', photo' if credit and 'photo' in credit else ''}]")

    full_spoken = "\n\n".join(s["spoken"] for s in segs) + "\n\n" + trailer
    write_roundup_files(pack, full_spoken, caption, hashtags, segs, checked_at)
    audio = synth_voice(full_spoken, pack)  # ONE TTS call for the whole day
    build_roundup_video(pack, segs, trailer, all_outlets, audio,
                        os.path.join(pack, "roundup.mp4"), metas)
    if audio.endswith(".wav"):  # mp3 stays as the quota-saving cache
        os.remove(audio)
    for _topic, map_png, _credit in metas:
        if map_png and os.path.exists(map_png):
            os.remove(map_png)
    print(f"built roundup.mp4 ({len(segs)} stories)")
    print(f"\nPack ready: {pack}\nReview roundup.md and every script.md "
          "before posting.")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        set_niche(sys.argv[1])  # python newsdesk.py tech
    main()
