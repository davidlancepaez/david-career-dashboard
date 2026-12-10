"""
GitHub Actions scraper (v2). Pulls sources that tend to block Apps Script, plus public ATS boards, then POSTs raw
listings to your Apps Script Web App, which does level-checking, scoring, dedup, storage and batched email alerts.
Env: APPS_SCRIPT_URL, APPS_SCRIPT_SECRET
Keep the slug lists below in sync with CONFIG in Code.gs (dedup makes overlap harmless).
"""
import os, sys, json, re, html, urllib.parse
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import xml.etree.ElementTree as ET

URL = os.environ["APPS_SCRIPT_URL"]
SECRET = os.environ["APPS_SCRIPT_SECRET"]
UA = {"User-Agent": "Mozilla/5.0 (compatible; AstralCareerBot/2.0)"}

S = requests.Session()
S.mount("https://", HTTPAdapter(max_retries=Retry(total=3, backoff_factor=1.5, status_forcelist=(429, 500, 502, 503, 504))))
S.headers.update(UA)

KALIBRR_QUERIES = ["internship", "summer intern", "consulting intern", "advisory intern", "strategy intern",
                   "business analyst intern", "operations intern", "project management intern", "finance intern",
                   "audit intern", "tax intern", "marketing intern", "sales intern", "supply chain intern",
                   "data analyst intern", "sgv", "pwc", "kpmg", "deloitte", "accenture", "unilever", "procter",
                   "nestle", "shopee"]
NEWS_QUERIES = ["BCG Emeralds Philippines", "P&G summer camp Philippines", "Unilever Future Leaders League Philippines",
                "summer internship 2027 Philippines students", "consulting internship Philippines students",
                "SGV internship program", "PwC Philippines internship", "KPMG Philippines internship",
                "Deloitte Philippines internship", "case competition Philippines 2027"]

# Starter slugs, unverified. A wrong slug just returns 404 and is skipped (printed in the log).
GREENHOUSE_BOARDS = ["airwallex", "deliveryhero", "thoughtworks", "paymongo", "xendit"]
LEVER_BOARDS = ["canva", "shopback", "xendit", "kumu", "ninjavan"]
SMARTRECRUITERS_COMPANIES = ["Visa", "Bosch", "McDonaldsCorporation", "Skechers", "Concentrix"]

LOCATION_OK = re.compile(r"(philippines|manila|makati|taguig|bgc|bonifacio|pasig|ortigas|quezon|cebu|remote|work from home|anywhere|apac|asia|southeast)", re.I)
INTERN_TITLE = re.compile(r"(intern|internship|summer|camp|apprentice|student|co-?op|undergrad|fellow|ojt|immersion|externship)", re.I)
STUDENT = re.compile(r"(intern|internship|ojt|camp|competition|case comp|emeralds|fellowship|apprentice|student|undergrad|co-?op|externship|immersion|bootcamp|summer program)", re.I)
NEWS_OK = re.compile(r"(intern(ship)?s?\b|\bcamp\b|competition|case comp|emeralds|fellowship|apprentice|applications? (are )?(now )?open|call for (applications|participants|entries)|registration (is )?open|summer program|early careers?)", re.I)
NEWS_BAD = re.compile(r"(layoff|lay off|lawsuit|stock|shares|earnings|profit|acquisition|acquires|ceo|resigns|scam|fake|warning|sues|arrest|killed|price|recall|investigation|quarter|revenue|dividend|strike|probe|fraud)", re.I)

errors = 0


def strip(t):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t or ""))).strip()


def get_json(url, **kw):
    global errors
    try:
        r = S.get(url, timeout=25, **kw)
        if r.status_code != 200:
            print(f"  skip {r.status_code}: {url[:90]}")
            return None
        return r.json()
    except Exception as e:
        errors += 1
        print(f"  fail {url[:90]}: {e}")
        return None


def kalibrr():
    out = []
    for q in KALIBRR_QUERIES:
        j0 = get_json("https://www.kalibrr.com/kjs/job_board/search",
                      params={"limit": 30, "offset": 0, "country": "Philippines", "text": q})
        for j in (j0 or {}).get("jobs", []):
            co = j.get("company") or {}
            desc = strip(j.get("description", "")) + " " + strip(j.get("qualifications", ""))
            title = j.get("name") or ""
            if not STUDENT.search(title + " " + desc):   # drop plain full-time roles early to keep payloads small
                continue
            out.append({"title": title, "company": co.get("name", ""),
                        "url": f"https://www.kalibrr.com/c/{co.get('code','company')}/jobs/{j.get('id')}",
                        "source": "Kalibrr", "location": "Philippines",
                        "deadline": j.get("application_end_date") or "", "description": desc[:1500]})
    return out


def news():
    out = []
    for q in NEWS_QUERIES:
        try:
            u = "https://news.google.com/rss/search?q=" + urllib.parse.quote(q + " when:30d") + "&hl=en-PH&gl=PH&ceid=PH:en"
            root = ET.fromstring(S.get(u, timeout=25).content)
            for it in root.findall("./channel/item")[:8]:
                raw = it.findtext("title") or ""
                t = re.sub(r"\s+-\s+[^-]{2,60}$", "", raw).strip()
                if NEWS_OK.search(t) and not NEWS_BAD.search(t):
                    out.append({"title": t, "company": it.findtext("source") or "News", "url": it.findtext("link"),
                                "source": "Google News", "location": "Philippines", "description": t})
        except Exception as e:
            print("news fail", q, e)
    return out


def greenhouse():
    out = []
    for b in GREENHOUSE_BOARDS:
        j0 = get_json(f"https://boards-api.greenhouse.io/v1/boards/{b}/jobs")
        for j in (j0 or {}).get("jobs", []):
            loc = (j.get("location") or {}).get("name", "")
            if INTERN_TITLE.search(j.get("title", "")) and (not loc or LOCATION_OK.search(loc)):
                out.append({"title": j["title"], "company": j.get("company_name") or b, "url": j["absolute_url"],
                            "source": "Greenhouse", "location": loc, "description": j["title"]})
    return out


def lever():
    out = []
    for b in LEVER_BOARDS:
        arr = get_json(f"https://api.lever.co/v0/postings/{b}", params={"mode": "json"})
        for j in (arr if isinstance(arr, list) else []):
            c = j.get("categories") or {}
            loc = c.get("location") or ""
            if (INTERN_TITLE.search(j.get("text", "")) or re.search("intern", c.get("commitment") or "", re.I)) and (not loc or LOCATION_OK.search(loc)):
                out.append({"title": j["text"], "company": b, "url": j["hostedUrl"], "source": "Lever", "location": loc,
                            "description": ((c.get("commitment") or "") + " " + (j.get("descriptionPlain") or ""))[:800]})
    return out


def smartrecruiters():
    out = []
    for c in SMARTRECRUITERS_COMPANIES:
        j0 = get_json(f"https://api.smartrecruiters.com/v1/companies/{urllib.parse.quote(c)}/postings",
                      params={"q": "intern", "country": "ph", "limit": 100})
        for j in (j0 or {}).get("content", []):
            typ = (j.get("typeOfEmployment") or {}).get("label", "")
            if INTERN_TITLE.search(j.get("name", "")) or re.search("intern", typ, re.I):
                loc = j.get("location") or {}
                out.append({"title": j["name"], "company": (j.get("company") or {}).get("name") or c,
                            "url": f"https://jobs.smartrecruiters.com/{c}/{j['id']}", "source": "SmartRecruiters",
                            "location": ", ".join(x for x in [loc.get("city"), loc.get("country")] if x),
                            "description": f"{typ} {j['name']}"})
    return out


def main():
    global errors
    items = []
    for fn in (kalibrr, news, greenhouse, lever, smartrecruiters):
        got = fn()
        print(f"{fn.__name__}: {len(got)}")
        items += got
    seen, uniq = set(), []
    for it in items:                                   # cheap local dedup; Apps Script does the real one
        k = (it.get("url") or "") or (it.get("company", "") + it.get("title", ""))
        if k and k not in seen:
            seen.add(k)
            uniq.append(it)
    print("total unique:", len(uniq))
    for i in range(0, len(uniq), 60):
        try:
            r = S.post(URL, data=json.dumps({"token": SECRET, "items": uniq[i:i + 60]}),
                       headers={"Content-Type": "text/plain"}, timeout=180)
            body = r.text[:200]
            print(r.status_code, body)
            if r.status_code != 200 or '"ok":false' in body.replace(" ", ""):
                errors += 1
        except Exception as e:
            errors += 1
            print("post failed:", e)
    if uniq and errors:
        sys.exit(1)                                    # surface failures in the Actions tab


if __name__ == "__main__":
    main()
