#!/usr/bin/env python3
"""Sono Bestie jobs crawler.

Reads employers.json, finds open sonographer-type jobs from each employer's own PUBLIC career site
(sitemap + schema.org JobPosting data, or the Workday career site's own search), and writes jobs.json.

Polite by design: honours robots.txt, identifies itself, waits between requests, and stores only
structured facts (title, date, place, type) plus a link back to the employer. It never copies job descriptions.
"""
import collections, hashlib, json, os, re, subprocess, sys, time, urllib.parse, urllib.robotparser

HERE = os.path.dirname(os.path.abspath(__file__))
UA = 'SonoBestieJobsBot/1.0 (+https://liondenwealth.github.io/sonobestie/; sonobestie@gmail.com)'
DELAY = float(os.environ.get('CRAWL_DELAY', '1.5'))
LIMIT = int(os.environ.get('CRAWL_LIMIT', '0'))  # employers to run (0 = all), for testing
ONLY = [x.strip().lower() for x in os.environ.get('CRAWL_ONLY', '').split(',') if x.strip()]

# A title must look like a sonography / echo / vascular-ultrasound job ...
INCLUDE = re.compile(r'sonograph|ultrasound|echocardiograph|\becho\b.{0,12}\btech|vascular\s+(tech|sonograph|lab)|\brdms\b|\brdcs\b|\brvt\b|\bsono\b', re.I)
# ... and not a physics / management / unrelated role
EXCLUDE = re.compile(r'physicist|physics|\bmanager\b|\bdirector\b|\bnurse\b|\bRN\b|physician|cardiologist|radiologist|\bMD\b|\bfellow\b|\bintern\b|veterinar', re.I)
URL_HINT = re.compile(r'sonograph|ultrasound|echocardiograph|sonog|vascular-tech|cardiac-sono|\brdms\b|\brvt\b|\brdcs\b', re.I)

STATES = {'alabama':'AL','alaska':'AK','arizona':'AZ','arkansas':'AR','california':'CA','colorado':'CO','connecticut':'CT','delaware':'DE','florida':'FL','georgia':'GA','hawaii':'HI','idaho':'ID','illinois':'IL','indiana':'IN','iowa':'IA','kansas':'KS','kentucky':'KY','louisiana':'LA','maine':'ME','maryland':'MD','massachusetts':'MA','michigan':'MI','minnesota':'MN','mississippi':'MS','missouri':'MO','montana':'MT','nebraska':'NE','nevada':'NV','new hampshire':'NH','new jersey':'NJ','new mexico':'NM','new york':'NY','north carolina':'NC','north dakota':'ND','ohio':'OH','oklahoma':'OK','oregon':'OR','pennsylvania':'PA','rhode island':'RI','south carolina':'SC','south dakota':'SD','tennessee':'TN','texas':'TX','utah':'UT','vermont':'VT','virginia':'VA','washington':'WA','west virginia':'WV','wisconsin':'WI','wyoming':'WY','district of columbia':'DC'}
ABBR = set(STATES.values())

last = [0.0]
robots = {}


def pause():
    wait = DELAY - (time.time() - last[0])
    if wait > 0:
        time.sleep(wait)
    last[0] = time.time()


def get(url):
    pause()
    r = subprocess.run(['curl', '-sL', '-m', '40', '--compressed', '-A', UA, url], capture_output=True)
    return r.stdout.decode('utf8', 'ignore')


def post_json(url, payload):
    pause()
    r = subprocess.run(['curl', '-s', '-m', '40', '-X', 'POST', '-H', 'Content-Type: application/json', '-A', UA, url, '-d', json.dumps(payload)], capture_output=True, text=True)
    try:
        return json.loads(r.stdout)
    except Exception:
        return {}


def robots_for(url):
    p = urllib.parse.urlparse(url)
    root = f'{p.scheme}://{p.netloc}'
    if root not in robots:
        txt = get(root + '/robots.txt')
        rp = urllib.robotparser.RobotFileParser()
        rp.parse(txt.splitlines())
        robots[root] = (rp, re.findall(r'(?im)^sitemap:\s*(\S+)', txt))
    return robots[root]


def allowed(url):
    return robots_for(url)[0].can_fetch(UA, url)


def sitemap_urls(sm, depth=0):
    x = get(sm)
    locs = re.findall(r'<loc>\s*([^<\s]+)\s*</loc>', x)
    if '<sitemapindex' in x and depth < 2:
        out = []
        for l in locs[:200]:
            out += sitemap_urls(l, depth + 1)
        return out
    return locs


def jobposting(html):
    for b in re.findall(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', html, re.S):
        try:
            d = json.loads(b)
        except Exception:
            continue
        items = d if isinstance(d, list) else d.get('@graph', [d]) if isinstance(d, dict) else []
        for it in items:
            if isinstance(it, dict) and it.get('@type') == 'JobPosting':
                return it
    return None


def place(jp):
    """(city, state-abbreviation, lat, lon) from a JobPosting."""
    loc = jp.get('jobLocation')
    loc = loc[0] if isinstance(loc, list) and loc else loc
    if not isinstance(loc, dict):
        return '', '', None, None
    a = loc.get('address', {}) if isinstance(loc.get('address'), dict) else {}
    city = (a.get('addressLocality') or '').strip()
    region = (a.get('addressRegion') or '').strip()
    st = region.upper() if region.upper() in ABBR else STATES.get(region.lower(), '')
    if not st and re.search(r',\s*([A-Z]{2})\s*(\d{5})?$', city):
        m = re.search(r',\s*([A-Z]{2})\s*(\d{5})?$', city)
        st, city = m.group(1), city[:m.start()].strip()
    if not st:
        m = re.search(r",\s*([A-Z]{2})\b", city)
        if m:
            city, st = city[:m.start()], m.group(1)
        else:
            for full, ab in STATES.items():
                m = re.search(r",\s*" + full + r"\b", city, re.I)
                if m:
                    city, st = city[:m.start()], ab
                    break
    if ' - ' in city or ',' in city:
        city = re.split(r' - |, ', city)[-1]
    city = city.strip()
    geo = loc.get('geo') if isinstance(loc.get('geo'), dict) else {}
    try:
        lat, lon = float(geo.get('latitude')), float(geo.get('longitude'))
    except Exception:
        lat = lon = None
    return city, st, lat, lon


def raw_locality(jp):
    loc = jp.get('jobLocation')
    loc = loc[0] if isinstance(loc, list) and loc else loc
    a = (loc or {}).get('address', {}) if isinstance(loc, dict) else {}
    return (a.get('addressLocality') or '') if isinstance(a, dict) else ''


def kind(t):
    t = ' '.join(t) if isinstance(t, list) else str(t or '')
    t = t.upper()
    if 'PART' in t:
        return 'part_time'
    if 'FULL' in t:
        return 'full_time'
    if 'PER_DIEM' in t or 'PRN' in t or 'TEMPORARY' in t or 'CONTRACT' in t:
        return 'per_diem'
    return 'other'


TAG = re.compile(r'<script.*?</script>|<style.*?</style>', re.S)
MONEY = r'(\d{1,3}(?:,\d{3})+|\d+(?:\.\d{1,2})?)'
RANGE = re.compile(r'\$\s?' + MONEY + r'\s*(k)?\s*(?:-|–|—|to)\s*\$?\s?' + MONEY + r'\s*(k)?(?:\s*(?:/|per|an?)?\s*(hr|hour|year|yr|annually))?', re.I)
NOT_PAY = re.compile(r'bonus|sign[- ]?on|relocation|tuition|stipend|incentive|reimburs|loan|retention|differential', re.I)


def page_text(html, jp):
    """Plain text of the posting page (scripts removed), plus the schema.org description if the page itself is a shell."""
    t = re.sub(r'<[^>]+>', ' ', TAG.sub(' ', html))
    d = (jp or {}).get('description') or ''
    if d:
        t += ' ' + re.sub(r'<[^>]+>', ' ', __import__('html').unescape(d))
    return re.sub(r'\s+', ' ', t)


def pay_from(jp, text):
    """(min, max, 'hr'|'yr') when the employer posts a pay range: schema.org baseSalary first, else a '$a - $b' range in the page text. Hourly stays hourly."""
    bs = (jp or {}).get('baseSalary')
    if isinstance(bs, dict):
        v = bs.get('value') if isinstance(bs.get('value'), dict) else bs
        try:
            lo, hi = float(v.get('minValue')), float(v.get('maxValue') or v.get('minValue'))
        except Exception:
            lo = hi = 0
        unit = str(v.get('unitText') or '').upper()
        if lo > 0:
            u = 'hr' if unit.startswith('HOUR') or hi <= 250 else 'yr'
            if (u == 'hr' and 18 <= hi <= 150) or (u == 'yr' and 40000 <= hi <= 320000):
                return round(lo, 2), round(hi, 2), u
    found = []
    for m in RANGE.finditer(text):
        if NOT_PAY.search(text[max(0, m.start() - 80):m.start()]):
            continue
        lo, hi = float(m.group(1).replace(',', '')), float(m.group(3).replace(',', ''))
        if m.group(2):
            lo *= 1000
        if m.group(4):
            hi *= 1000
        unit = (m.group(5) or '').lower()
        u = 'hr' if unit.startswith('h') else 'yr' if unit.startswith(('y', 'a')) else ('hr' if hi <= 250 else 'yr')
        if lo > hi or not ((u == 'hr' and 18 <= lo and hi <= 150) or (u == 'yr' and 40000 <= lo and hi <= 320000)):
            continue
        found.append((lo, hi, u))
    if not found:
        return None
    first = found[0]
    same = [f for f in found if f[2] == first[2]]
    lo, hi = min(f[0] for f in same), max(f[1] for f in same)
    if hi / lo > 2.5:
        lo, hi = first[0], first[1]
    return round(lo, 2), round(hi, 2), first[2]


SHIFT_WORD = {'night': 'night', 'nights': 'night', 'noc': 'night', 'overnight': 'night', 'evening': 'evening', 'evenings': 'evening', 'day': 'day', 'days': 'day', 'rotating': 'rotating', 'rotate': 'rotating', 'variable': 'rotating', 'weekend': 'weekend', 'weekends': 'weekend'}


def shift_from(title, html, text):
    """'night' | 'evening' | 'day' | 'rotating' | 'weekend' when the posting says so: in the title, a 'Shift: Nights' line, or the employer's own shift tag."""
    t = re.search(r'\b(nights?|noc|overnight|evenings?|weekends?)\b|\b(days)\b|\bday shift\b', title, re.I)
    if t:
        return SHIFT_WORD.get((t.group(1) or t.group(2) or 'day').lower(), 'day')
    m = re.search(r'custom_fields\.Shift-(Night|Day|Evening|Rotating)', html, re.I)
    if m:
        return SHIFT_WORD[m.group(1).lower()]
    m = re.search(r'\bshift\s*[:\-]?\s*(nights?|evenings?|days?|rotating|rotate|weekends?)\b', text, re.I)
    if m:
        return SHIFT_WORD[m.group(1).lower()]
    m = re.search(r'\b(\d+[- ]hour\s+)?(night|evening|day)\s+shift\b', text[:3000], re.I)
    if m:
        return SHIFT_WORD[m.group(2).lower()]
    return None


# Only the employer's own words to sonographers count. A bare "new grad" does not: many career sites carry a
# "New Grad Nursing" menu link, or a bonus rule about new-graduate nurses, on every page.
NEW_GRAD = re.compile(r"new[ -]?grad(?:uate)?s?(?: and [\w -]{3,40}?)? (?:are |is )?(?:welcome|encouraged|accepted|considered)"
                      r"|(?:we (?:love|welcome)|open to|will (?:consider|train)|accepting|considering) new[ -]?grad(?:uate)?s?"
                      r"|(?:designed|ideal|perfect|great) for (?:recent|new)[ -]grad(?:uate)?s?"
                      r"|recent graduates [\w ,-]{0,50}?(?:welcome|encouraged)"
                      r"|new graduates (?:require|need|must|of an accredited)"
                      r"|\bNEWGRADIMAGING\b", re.I)
NOT_SONO = re.compile(r'\b(?:RN|nurs\w*|resident|residency)\b', re.I)


def new_grad(title, text):
    """True only when the posting itself says new graduates are wanted or accepted for this job."""
    if re.search(r'\b(?:lead|senior|supervisor|III|IV)\b', title, re.I):
        return False
    return any(not NOT_SONO.search(text[m.start():m.end() + 40]) for m in NEW_GRAD.finditer(text))


# "No experience listed": the requirements never ask for past work experience. When in doubt, False.
NOT_ENTRY = re.compile(r'\b(?:lead|senior|sr|supervisor|coordinator|chief|specialist|specialty|perinat\w*|mfm|fetal|educator|instructor|assistant|aide|student|III|IV)\b', re.I)
# lines on every page of a site that mention experience but ask for none
BOILER = re.compile(r"candidate.?s years of relevant work experience|up to five years of experience|(?:patient|customer|employee|candidate|guest|member|care|user|web(?:site)?|browsing|service|consumer|positive|exceptional|excellent|digital)[ -]experiences?\b"
                    r"|(?:based (?:up)?on|depend\w* (?:up)?on|factors|commensurate with|determined by|taking into account|account for|reflects?)[^.\d]{0,220}?\bexperience\b", re.I)
NO_EXP = re.compile(r"\bexperience:? (?:N/A|none|not required)\b|\bno (?:prior |previous )?(?:work )?experience (?:is )?(?:required|necessary|needed)\b", re.I)
SCHOOL = re.compile(r"accredited|graduat\w+ (?:of|from)|(?:sonography|ultrasound)[\w /-]{0,30}(?:program|school)|registry[- ]eligible", re.I)


def no_experience(title, text):
    """True only when the requirements are on the page and none of them asks for past experience."""
    if NOT_ENTRY.search(title):
        return False
    if NO_EXP.search(text) and not re.search(r'\b(?:\d+|one|two|three|four|five)\b[^.]{0,25}\b(?:years?|months?|yrs?)\b[^.]{0,40}\bexperience', BOILER.sub(' ', text), re.I):
        return True
    rest = BOILER.sub(' ', text)
    return bool(SCHOOL.search(text)) and not re.search(r'\bexperienced?\b', rest, re.I)


# PRN goes by many names: per diem, casual, on call, as needed. The title, or the posting's own schedule line, has to say it.
PRN_TITLE = re.compile(r"\bprn\b|\bper[ -]?diem\b|\bcasual\b|\bon[ -]call\b|\bas[ -]needed\b", re.I)
PRN_LINE = re.compile(r"\bschedule\s*:\s*(?:prn|per[ -]?diem|casual)\b|\bScheduleField-Per-Diem\b|\bemployment type\s*:?\s*(?:prn|per[ -]?diem|(?:seasonal/)?casual)\b", re.I)


def is_prn(title, text):
    return bool(PRN_TITLE.search(title) or PRN_LINE.search(text))


STOPW = r'(?:Status|Category|Apply|Schedule|Work|Mass|Job|Employees|Shift|Department|About|Requisition|Bargaining|Skip|Full|Part|Per|Hours|Pay|Posted|Employment|Remote|Travel)\b'
OTHER_SITE = re.compile(r'clinic|imaging|outpatient|medical offices?|\boffices?\b|physicians|urgent care|medical group|ambulatory|women.?s (health|center)|(cancer|breast|surgery|diagnostic|heart|vascular|care) center|medical plaza|medical (pavilion|building)|\bmob\b|health center|\bmg\b|radiology associates|lab\b', re.I)
HOSPITAL = re.compile(r'hospital|medical center|\bmc\b|health system|regional medical|heart institute|children.?s|medical campus|\bumc\b', re.I)


def facility_from(html, text, raw):
    """The site name when the posting states it (a hospital, imaging center, clinic ...), short, or ''."""
    m = re.search(r'custom_fields\.Facility-([A-Za-z0-9-]+)', html)
    if m:
        return m.group(1).replace('-', ' ')[:60]
    m = re.search(r'Department:\s*\d+\s*([^-|]{3,60}?)\s+-\s', text)
    if m:
        return m.group(1).strip()
    m = re.search(r'\b(?:Facility|Site|Work Location|Location)\s*:\s*(.{3,80}?)(?=\s+' + STOPW + r'|$)', text)
    if m:
        v = re.split(r'Facility\s*:\s*', m.group(1))[-1].strip(' .,-')
        if not re.fullmatch(r"[A-Z][A-Za-z.' -]+, (?:[A-Z]{2}|[A-Z][a-z]+)", v):  # a bare 'City, ST' says nothing about the site
            return re.sub(r'\s+\d{2,}.*$', '', v)[:60]
    m = re.search(r'\bHospital\s*-\s*[^-]{2,60}?\s*-\s*[A-Za-z ]+? Department', text)
    if m:
        return 'Hospital'
    return raw if re.search(r'hospital|clinic|imaging|center|medical|office', raw or '', re.I) else ''


def site_kind(fac, title):
    """'hospital' or 'other' (clinic, imaging center, medical office ...), None when the posting does not say."""
    for t in (fac, title):
        if not t:
            continue
        if OTHER_SITE.search(t):
            return 'other'
        if HOSPITAL.search(t):
            return 'hospital'
    return None


WD_RE = re.compile(r'https://([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)')
WD_HINT = {}
WD_LOC = {}
WD_TERMS = ['sonographer', 'ultrasound', 'echocardiograph', 'vascular technologist']


def workday_links(base):
    m = WD_RE.search(base) or WD_RE.search(get(base))
    if not m:
        return None
    org, wd, site = m.groups()
    root = f'https://{org}.{wd}.myworkdayjobs.com'
    api = f'{root}/wday/cxs/{org}/{site}/jobs'
    if not allowed(api):
        return []
    seen, out = set(), []
    for term in WD_TERMS:
        for offset in range(0, 400, 20):
            d = post_json(api, {'appliedFacets': {}, 'limit': 20, 'offset': offset, 'searchText': term})
            ps = d.get('jobPostings', [])
            for p in ps:
                if p['externalPath'] in seen or not INCLUDE.search(p['title']) or EXCLUDE.search(p['title']):
                    continue
                seen.add(p['externalPath'])
                link = f'{root}/{site}{p["externalPath"]}'
                WD_HINT[link] = [b for b in p.get('bulletFields', []) if b][1:]
                WD_LOC[link] = p.get('locationsText') or ''
                out.append(link)
            if len(ps) < 20:
                break
    return out



GEO_FILE = os.path.join(HERE, 'geocache.json')
try:
    GEO = json.load(open(GEO_FILE))
except Exception:
    GEO = {}
NOMINATIM = 'https://nominatim.openstreetmap.org/search'


FULL = {v: k.title() for k, v in STATES.items()}


def _nominatim(q):
    time.sleep(1.1)  # Nominatim's usage policy: at most 1 request per second
    qs = urllib.parse.urlencode({'q': q, 'format': 'jsonv2', 'addressdetails': 1, 'limit': 5, 'countrycodes': 'us'})
    r = subprocess.run(['curl', '-s', '-m', '30', '-A', UA, f'{NOMINATIM}?{qs}'], capture_output=True, text=True)
    try:
        return json.loads(r.stdout)
    except Exception:
        return []


def geocode(query, allowed_states):
    """(city, state, lat, lon) via OpenStreetMap Nominatim, cached. Tries the employer's states in order.
    Street addresses and plain city names get a city and coordinates; hospital / clinic names only a state (their match is less reliable)."""
    key = f'{query}|{",".join(allowed_states)}'
    if key in GEO:
        v = GEO[key]
        return tuple(v) if v else None
    street = bool(re.match(r'^\d', query.strip()))
    plain_city = bool(re.fullmatch(r"[A-Z][A-Za-z.'-]+(?: [A-Z][A-Za-z.'-]+){0,2}", query.strip())) and not re.search(r'center|clinic|hospital|medical|health|building|campus|pavilion|care|institute', query, re.I)
    best = None
    for st in (list(allowed_states)[:4] or [None]):
        for hit in _nominatim(f'{query}, {FULL[st]}' if st else query):
            a = hit.get('address', {})
            hst = STATES.get((a.get('state') or '').lower(), '')
            if not hst or (st and hst != st):
                continue
            if hit.get('addresstype') in ('county', 'state', 'region', 'country', 'state_district', 'administrative'):
                continue
            city = a.get('city') or a.get('town') or a.get('village') or a.get('hamlet') or a.get('suburb') or ''
            if not city:
                continue
            if street or plain_city:
                best = (city, hst, float(hit['lat']), float(hit['lon']))
            else:
                best = ('', hst, None, None)
            break
        if best:
            break
    GEO[key] = list(best) if best else None
    return best



STOP = set('adventhealth advocate aurora hospital medical center ctr clinic health healthcare campus pavilion building cancer institute city region main primary care physicians group mg ah ahmg de the and of st saint hospitals'.split())


def state_in_text(raw):
    """A state named as its own part of the location text: 'New Orleans - Region - Louisiana', 'WI, Minocqua', 'Boston-MA', 'Florida Weston Hospital'.
    Never a street name ('2900 W Oklahoma Ave')."""
    parts = [p.strip() for p in re.split(r' - |, |-', raw) if p.strip()]
    for p in parts:
        if p.lower() in STATES:
            return STATES[p.lower()]
        if p in ABBR:
            return p
    if parts and not re.match(r'^\d', raw.strip()):
        first = parts[0].lower()
        for full, ab in STATES.items():
            if first.startswith(full + ' '):
                return ab
    return ''


def city_from_name(raw, states):
    """'ADVENTHEALTH CASTLE ROCK' -> the one place name left once brand and facility words are removed, accepted only if the map agrees."""
    words = [w for w in re.sub(r'[^A-Za-z ]', ' ', raw).split() if w.lower() not in STOP and len(w) > 1]
    if not words or len(words) > 3:
        return None
    cand = ' '.join(words).title()
    for st in list(states)[:6]:
        for hit in _nominatim(f'{cand}, {FULL[st]}'):
            a = hit.get('address', {})
            if STATES.get((a.get('state') or '').lower(), '') != st:
                continue
            city = a.get('city') or a.get('town') or a.get('village') or a.get('hamlet') or ''
            if city and city.lower() == cand.lower():
                return (city, st, float(hit['lat']), float(hit['lon']))
    return None


EMP_STATES = {e['name']: list(e.get('states', [])) for e in json.load(open(os.path.join(HERE, 'employers.json')))}


def fill_places(jobs):
    """Give every job a state and coordinates: parse what the employer wrote, then look the rest up."""
    by_emp = collections.defaultdict(collections.Counter)
    for j in jobs:
        if j['state']:
            by_emp[j['employer']][j['state']] += 1
    for j in jobs:
        emp_states = EMP_STATES.get(j['employer'], []) + [s for s, n in by_emp[j['employer']].most_common(6) if s not in EMP_STATES.get(j['employer'], [])]
        if not j['state']:
            raw = j.get('raw') or j['city']
            m = re.match(r"^([A-Za-z .'-]+)-([A-Z]{2})$", raw.strip())  # Workday style "Boston-MA"
            tx = state_in_text(raw) if not m else ''
            if m:
                j['city'], j['state'] = m.group(1).strip(), m.group(2)
            elif tx:
                j['state'] = tx
                lead = re.split(r' - |, ', raw)[0 if not re.match(r'^[A-Z]{2},', raw.strip()) else -1].strip()
                if lead and not re.search(r'\d|locations', lead, re.I) and len(lead) < 26 and not re.search(r'center|clinic|hospital|medical|campus', lead, re.I):
                    g2 = geocode(f'{lead}', [tx])
                    if g2 and g2[2] is not None:
                        j['city'], j['lat'], j['lon'] = g2[0], g2[2], g2[3]
            else:
                clean = re.sub(r'\([^)]*\)', '', raw).strip(' -,')
                tries = [clean]
                g = None
                for q in tries:
                    g = geocode(q, emp_states)
                    if g:
                        break
                if not g and emp_states and not re.match(r'^\d', clean):
                    g = city_from_name(clean, emp_states)
                if g:
                    j['city'] = g[0] if g[0] else ('' if (not j['city'] or re.search(r'\d', j['city']) or j['city'] == raw) else j['city'])
                    j['state'] = g[1]
                    if g[2] is not None:
                        j['lat'], j['lon'] = g[2], g[3]
        if j['state'] and j['lat'] is None and j['city']:
            g = geocode(j['city'], [j['state']])  # the bare city: "City, ST" is not seen as a plain city name and gets no coordinates
            if g:
                j['lat'], j['lon'] = g[2], g[3]
    for j in jobs:  # never show a street, clinic name or building as a city
        if not j['state'] or re.search(r'\d|center|clinic|hospital|medical|health|building|campus|pavilion|institute', j['city'] or '', re.I):
            j['city'] = j['city'] if j['state'] and j['lat'] is not None and not re.search(r'\d', j['city'] or '') and len(j['city'] or '') < 26 else ''
    json.dump(GEO, open(GEO_FILE, 'w'), indent=0)
    return jobs


def crawl_employer(e):
    name, base = e['name'], e['base']
    links = workday_links(base)
    if links is None:
        _, sms = robots_for(base)
        cands = [s for s in sms if 'sitemap' in s.lower()] or [base.rstrip('/') + '/sitemap.xml']
        urls = []
        for sm in cands[:3]:
            urls = sitemap_urls(sm)
            if urls:
                break
        links = [u for u in urls if URL_HINT.search(urllib.parse.unquote(u))]
    jobs = []
    for u in links:
        if not allowed(u):
            continue
        html = get(u)
        jp = jobposting(html)
        if not jp:
            continue
        title = (jp.get('title') or '').strip()
        if not title or not INCLUDE.search(title) or EXCLUDE.search(title):
            continue
        city, st, lat, lon = place(jp)
        if not st:  # Workday's own search result lists the state / city next to the job id
            for b in WD_HINT.get(u, []):
                ab = b.upper() if b.upper() in ABBR else STATES.get(b.lower(), '')
                if ab:
                    st = ab
                elif not city or city == jp.get('title'):
                    city = b
        text = page_text(html, jp)
        pay = pay_from(jp, text)
        jobs.append({
            'id': hashlib.sha1(u.encode()).hexdigest()[:12], 'employer': name, 'title': title,
            'payMin': pay[0] if pay else None, 'payMax': pay[1] if pay else None, 'payUnit': pay[2] if pay else None,
            'shift': shift_from(title, html, text), 'facility': (fac := facility_from(html, text, WD_LOC.get(u, ''))), 'site': site_kind(fac, title),
            'posted': (jp.get('datePosted') or '')[:10], 'expires': (jp.get('validThrough') or '')[:10] or None,
            'type': 'per_diem' if is_prn(title, text) else kind(jp.get('employmentType')), 'city': city, 'state': st, 'lat': lat, 'lon': lon, 'url': u,
            'raw': WD_LOC.get(u) or raw_locality(jp), 'newGrad': new_grad(title, text), 'noExp': no_experience(title, text),
        })
    return jobs


def main():
    prev = {}
    try:
        prev = {j['id']: j for j in json.load(open(os.path.join(HERE, 'jobs.json')))['jobs']}
    except Exception:
        pass
    employers = [e for e in json.load(open(os.path.join(HERE, 'employers.json'))) if e.get('enabled', True)]
    if ONLY:
        employers = [e for e in employers if e['name'].lower() in ONLY]
    if LIMIT:
        employers = employers[:LIMIT]
    now = time.strftime('%Y-%m-%d', time.gmtime())
    jobs, stats = {}, collections.OrderedDict()
    for e in employers:
        try:
            got = crawl_employer(e)
        except Exception as ex:
            got = []
            print(f"{e['name']}: error {ex}", flush=True)
        # if an employer suddenly returns nothing, keep its previous jobs for one run instead of wiping them
        if not got:
            got = [j for j in prev.values() if j['employer'] == e['name']]
            for j in got:
                j['stale'] = True
        for j in got:
            old = prev.get(j['id'])
            j['firstSeen'] = old['firstSeen'] if old else now
            jobs[j['id']] = j
        stats[e['name']] = len(got)
        print(f"{e['name']:28} {len(got):>4}", flush=True)
    out = fill_places([j for j in jobs.values() if not (j['expires'] and j['expires'] < now)])
    out.sort(key=lambda j: (j['posted'] or '', j['firstSeen']), reverse=True)
    payload = {'generated': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'count': len(out), 'employers': stats, 'jobs': out}
    json.dump(payload, open(os.path.join(HERE, 'jobs.json'), 'w'), indent=None, separators=(',', ':'))
    print(f'wrote {len(out)} jobs from {sum(1 for v in stats.values() if v)} employers')


if __name__ == '__main__':
    main()
