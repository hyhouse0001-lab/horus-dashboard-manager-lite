"""Autonomous, bounded museum open-access curator. No user credentials or scraping."""
import json, logging, re, time, unicodedata, hashlib, threading, shutil
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import urlencode, urlsplit, urljoin
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPRedirectHandler
import asset_manager as assets
ROOT = Path("/homeassistant/www/horus/curated-gallery")
LOG = logging.getLogger("horus-gallery")
STATUS = Path("/data/horus-gallery-curator-status.json")
STATUS_LOCK = threading.Lock()

ARTISTS = [
  "Ernie Barnes",
  "Archibald Motley",
  "Romare Bearden",
  "Frank Morrison",
  "Kerry James Marshall",
  "Kadir Nelson",
  "Henry Taylor",
  "Annie Lee",
  "Paul Goodnight",
  "B. Robert Moore",
  "Heitor dos Prazeres",
  "Palmer Hayden",
  "Sargent Claude Johnson",
  "Loïs Mailou Jones",
  "John Wilson",
  "Hughie Lee-Smith",
  "Charles White",
  "Edward Mitchell Bannister",
  "Walter Henry Williams",
  "Norman Lewis",
  "William H. Johnson",
  "Jacob Lawrence",
  "Aaron Douglas",
  "Ellis Wilson",
  "Benny Andrews",
  "John Biggers",
  "Elizabeth Catlett",
  "Hale Woodruff",
  "Horace Pippin",
  "Eldzier Cortor",
  "Cándido Bidó",
  "Rafael Tufiño",
  "Myrna Báez",
  "Raelis Vasquez",
  "Samuel Lind",
  "Barkley L. Hendricks",
  "Lynette Yiadom-Boakye",
  "Jordan Casteel",
  "Amoako Boafo",
  "Titus Kaphar"
]
ALIASES = {"archibald motley": {"archibald john motley jr","archibald j motley jr","archibald motley jr","archibald john motley"}, "william h johnson":{"william henry johnson"},"lois mailou jones":{"lois jones"}}
API_HOSTS = {"api.artic.edu", "collectionapi.metmuseum.org", "openaccess-api.clevelandart.org"}
IMAGE_HOSTS = {"www.artic.edu","iiif.artic.edu","images.metmuseum.org","openaccess-cdn.clevelandart.org"}
MAX_IMAGE=4_000_000
MAX_WORKS=160          # catalog bound: eligible reserve + works still finishing their last showing
PER_ARTIST=4           # eligible works per approved artist (variety); roster is fixed, never widened
INTERVAL=86400         # full scan cadence
CYCLE=900              # reserve check / retirement cadence (15 min)
# Owner rule: no work is ever shown more than MAX_VIEWS times. Showings are counted household-wide by
# gallery_observations (idempotent per exposure). A work that reached the cap is retired in a journaled
# transaction (catalog entry removed, file moved to quarantine, permanent history entry written) and
# never fetched again. The kiosk enforces the same cap and shows an interlude rather than a 4th showing.
MAX_VIEWS=3
# Owner deferred the strict cap. Keep experimental retirement code inactive; discovery is independent.
STRICT_VIEW_CAP=False
SHOW_MS=10*60*1000     # one showing on the kiosk (ambient_rotate_minutes)
PROTECT_MS=2*SHOW_MS   # never retire a work displayed this recently (it may be on the wall now)
SHOWINGS_PER_DAY=144   # 24 h / 10 min
RESERVE_LOW=96         # eligible works below which replenishment starts (~2 days of consumption)
RESERVE_FILL=128       # replenish up to this many eligible works
PAGE_BUDGET=40         # museum API pages per cycle (politeness + bounded runtime)
RECHECK_EXHAUSTED=30*86400  # re-scan an exhausted artist/source after 30 days (new acquisitions)
RETIRED=Path("/data/horus-gallery-retired.json")
RETIRED_MAX_BYTES=50_000_000   # hard bound; above it retirement stops (fails closed), it never evicts
JOURNAL=Path("/data/horus-gallery-retire-journal.json")
PROGRESS=Path("/data/horus-gallery-progress.json")
QUARANTINE=Path("/data/horus-gallery-quarantine")
QUARANTINE_DAYS=30
class RateLimited(Exception):
    def __init__(self,retry_after): super().__init__("rate limited");self.retry_after=retry_after
class LedgerUnreadable(Exception): pass
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None
OPENER=build_opener(NoRedirect())
def normalize(s):
    return " ".join(re.findall(r"[a-z0-9]+",unicodedata.normalize("NFKD",str(s)).encode("ascii","ignore").decode().lower()))
def matches(name, artist):
    n=normalize(name)
    a=normalize(artist)
    return n==a or n in ALIASES.get(a,set())
def safe_url(url,hosts):
    p=urlsplit(url)
    return p.scheme=="https" and p.hostname in hosts and not p.username and not p.password and p.port in (None,443)
def get(url,hosts,limit):
    if not safe_url(url,hosts):
        raise ValueError("unapproved endpoint")
    attempts=0
    for _ in range(6):
        req=Request(url,headers={"User-Agent":"HORUS-Living-Gallery/1.2 (private museum display)","Accept":"*/*"})
        try:
            with OPENER.open(req,timeout=12) as r:
                b=r.read(limit+1)
            break
        except HTTPError as exc:
            if exc.code in (429,503):
                try: wait=int(exc.headers.get("Retry-After","") or 0)
                except ValueError: wait=0
                exc.close();raise RateLimited(min(max(wait,300),6*3600))
            if exc.code>=500 and attempts<2:
                attempts+=1;exc.close();time.sleep(2*attempts);continue
            if exc.code not in (301,302,303,307,308): raise
            target=urljoin(url,exc.headers.get("Location",""))
            exc.close()
            if not safe_url(target,hosts): raise ValueError("unapproved redirect")
            url=target
    else: raise ValueError("too many redirects")
    if len(b)>limit: raise ValueError("response too large")
    return b
def obj(url):
    return json.loads(get(url,API_HOSTS,2_000_000))
def query(url,**params):
    return obj(url+"?"+urlencode(params))
def text(s,maxlen=400):
    return str(s or "").strip()[:maxlen]
def medium_ok(s):
    n=normalize(s)
    return any(w in n.split() for w in ("painting","paintings","print","prints","drawing","drawings","watercolor","collage","lithograph","woodcut","etching","screenprint","pastel"))
def record(source,id,artist,title,year,medium,credit,link,image):
    if not re.fullmatch(r"[0-9]{1,20}",str(id)) or not safe_url(image,IMAGE_HOSTS) or not title or not medium_ok(medium):
        return None
    return {"id":source+"-"+str(id),"artist":text(artist),"title":text(title),"year":text(year),"medium":text(medium),"credit":text(credit),"source":{"aic":"Art Institute of Chicago","cma":"Cleveland Museum of Art","met":"The Metropolitan Museum of Art"}[source],"source_url":link,"rights":"Public domain / CC0","remote":image}

# ---------------------------------------------------------------- sources (paged)
# Each source returns (records, next_cursor); next_cursor None means this artist/source is exhausted.
def aic(artist,cursor=None):
    page=int(cursor or 1)
    fields="id,title,artist_title,date_display,artwork_type_title,medium_display,credit_line,is_public_domain,image_id"
    response=query("https://api.artic.edu/api/v1/artworks/search",q=artist,fields=fields,limit=24,page=page)
    base=response.get("config",{}).get("iiif_url") or "https://www.artic.edu/iiif/2"
    if not safe_url(base,IMAGE_HOSTS): raise ValueError("unapproved IIIF endpoint")
    out=[]
    for x in response.get("data",[]):
        if x.get("is_public_domain") is not True or not matches(x.get("artist_title"),artist): continue
        img=x.get("image_id") or ""
        if not re.fullmatch(r"[a-fA-F0-9-]{36}",img): continue
        out.append(record("aic",x["id"],x["artist_title"],x.get("title"),x.get("date_display"),x.get("artwork_type_title"),x.get("credit_line"),"https://www.artic.edu/artworks/"+str(x["id"]),base.rstrip("/")+"/"+img+"/full/843,/0/default.jpg"))
    total=int((response.get("pagination") or {}).get("total_pages") or 0)
    return out,(page+1 if page<min(total,40) else None)
def cma(artist,cursor=None):
    skip=int(cursor or 0)
    response=query("https://openaccess-api.clevelandart.org/api/artworks",artists=artist,cc0=1,has_image=1,limit=24,skip=skip)
    out=[]
    for x in response.get("data",[]):
        creators=x.get("creators") or []
        names=[str(y.get("description","")).split(" (")[0] for y in creators if y.get("role") in ("artist","Artist","painter","Painter","printmaker","Printmaker",None)]
        if x.get("share_license_status")!="CC0" or not any(matches(n,artist) for n in names): continue
        img=((x.get("images") or {}).get("web") or {}).get("url","")
        out.append(record("cma",x["id"],artist,x.get("title"),x.get("creation_date"),x.get("type"),x.get("creditline"),"https://www.clevelandart.org/art/"+str(x.get("accession_number","")),img))
    total=int((response.get("info") or {}).get("total") or 0)
    return out,(skip+24 if skip+24<min(total,960) else None)
def met(artist,cursor=None):
    offset=int(cursor or 0)
    params=dict(q=artist,hasImages="true",artistOrCulture="true")
    try: result=query("https://collectionapi.metmuseum.org/public/collection/v1.1/search",**params)
    except HTTPError as exc:
        if exc.code not in (404,410): raise
        result=query("https://collectionapi.metmuseum.org/public/collection/v1/search",**params)
    ids=[i for i in (result.get("objectIDs") or []) if isinstance(i,int)][:600]
    out=[]
    for id in ids[offset:offset+12]:
        x=obj("https://collectionapi.metmuseum.org/public/collection/v1/objects/"+str(id))
        if x.get("isPublicDomain") is not True or not matches(x.get("artistDisplayName"),artist): continue
        out.append(record("met",id,x["artistDisplayName"],x.get("title"),x.get("objectDate"),x.get("classification") or x.get("objectName"),x.get("creditLine"),"https://www.metmuseum.org/art/collection/search/"+str(id),x.get("primaryImageSmall") or x.get("primaryImage") or ""))
    return out,(offset+12 if offset+12<len(ids) else None)
SOURCES=(aic,cma,met)

# ---------------------------------------------------------------- identity / dedupe
_STOP={"the","a","an"}
def work_key(artist,title,year=""):
    """Cross-museum identity: same approved artist + normalised title + first year = same work.
    Collapses alternate impressions/copies and re-photographed versions held by different museums."""
    t=[w for w in normalize(title).split() if w not in _STOP]
    y=re.search(r"(1[5-9][0-9]{2}|20[0-9]{2})",str(year or ""))
    return normalize(artist)+"|"+" ".join(t)+"|"+(y.group(1) if y else "")

# ---------------------------------------------------------------- local files
def path(name):
    if not re.fullmatch(r"(?:[a-z]+-[0-9]+\.jpg|catalog\.json)",name): raise ValueError("bad local name")
    p=ROOT/name
    if not ROOT.parent.is_dir() or any(x.is_symlink() for x in (p,*p.parents)): raise ValueError("unsafe gallery path")
    return p
def existing():
    p=path("catalog.json")
    if not p.is_file() or p.stat().st_size>600000: return []
    try:
        rows=json.loads(p.read_bytes()).get("works",[])
        return [r for r in rows if re.fullmatch(r"[a-z]+-[0-9]+",r["id"]) and path(r["id"]+".jpg").is_file() and path(r["id"]+".jpg").stat().st_size<=MAX_IMAGE and hashlib.sha256(path(r["id"]+".jpg").read_bytes()).hexdigest()==r.get("sha256")]
    except (ValueError,KeyError,TypeError,OSError): return []
def jpeg(raw):
    return len(raw)>1024 and raw[:3]==b"\xff\xd8\xff" and raw.endswith(b"\xff\xd9")
def now():
    return datetime.now(timezone.utc).isoformat()
def _safe(p):
    if p.is_symlink(): raise ValueError("unsafe path "+p.name)
    return p
def _load(p,default,limit):
    _safe(p)
    if not p.exists(): return default
    if p.stat().st_size>limit: raise LedgerUnreadable(p.name+" exceeds bound")
    return json.loads(p.read_text())
def _store(p,data,mode=0o600):
    _safe(p);assets.atomic(p,json.dumps(data,ensure_ascii=False,sort_keys=True).encode(),mode)

def read_status():
    with STATUS_LOCK:
        try:
            if STATUS.is_symlink(): raise ValueError("unsafe status path")
            return json.loads(STATUS.read_text())
        except (OSError,ValueError,TypeError):
            return {"phase":"unknown"}
def save_status(status):
    with STATUS_LOCK:
        if STATUS.is_symlink(): raise ValueError("unsafe status path")
        assets.atomic(STATUS,json.dumps(status,ensure_ascii=False).encode(),0o600)

# ---------------------------------------------------------------- durable retirement history
def _valid_retired(d):
    return isinstance(d,dict) and d.get("schema")==2 and isinstance(d.get("works"),dict) and all(isinstance(v,dict) and "key" in v for v in d["works"].values())
def read_retired():
    """Permanent history {id: {key, artist, title, year, source, retired_at, displays, row}}. Never evicted.
    A corrupt file is NOT treated as empty: fall back to the last good backup if valid, else raise."""
    bak=RETIRED.with_suffix(".json.bak")
    try:
        d=_load(RETIRED,None,RETIRED_MAX_BYTES)
        if d is None and not _safe(bak).exists(): return {"schema":2,"works":{}}
        if d is not None and isinstance(d,dict) and d.get("schema")==1:   # migrate 0.3.47-pre format
            d={"schema":2,"works":{i:{"key":"","retired_at":None} for i in d.get("ids",[])}}
        if _valid_retired(d): return d
        raise ValueError("invalid retired ledger")
    except (ValueError,OSError,TypeError) as exc:
        try:
            d=_load(bak,None,RETIRED_MAX_BYTES)
            if _valid_retired(d):
                LOG.warning("Retired-works history unreadable (%s); using last good backup",type(exc).__name__)
                return dict(d,restored_from_backup=True)
        except (ValueError,OSError,TypeError): pass
        raise LedgerUnreadable("retired-works history unreadable") from exc
def save_retired(d):
    d={k:v for k,v in d.items() if k!="restored_from_backup"}
    if len(json.dumps(d))>RETIRED_MAX_BYTES: raise LedgerUnreadable("retired-works history at bound")
    if _safe(RETIRED).exists():
        try:
            if _valid_retired(json.loads(RETIRED.read_text())): assets.atomic(RETIRED.with_suffix(".json.bak"),RETIRED.read_bytes(),0o600)
        except (ValueError,OSError): pass
    _store(RETIRED,d)

# ---------------------------------------------------------------- display ledger (household showings)
def _ledger():
    import gallery_observations
    try: return gallery_observations.read()
    except Exception as exc: raise LedgerUnreadable("display ledger unreadable") from exc
def shown(ledger,image):
    v=((ledger or {}).get(image) or {}).get("displays",0)
    return v if isinstance(v,int) and v>=0 else 0

# ---------------------------------------------------------------- transactional retirement
def select_retirements(rows,ledger,now_ms):
    """Works at the cap that are not possibly on the wall right now."""
    out=[]
    for r in rows:
        row=(ledger or {}).get(r.get("image")) or {}
        if shown(ledger,r.get("image"))>=MAX_VIEWS and now_ms-int(row.get("last_displayed") or 0)>=PROTECT_MS:
            out.append(r)
    return out
def _quarantine(id):
    QUARANTINE.mkdir(parents=True,exist_ok=True);_safe(QUARANTINE)
    return QUARANTINE/(id+".jpg")
def retire(rows,gone,ledger):
    """Journaled: prepare -> history -> catalog -> files -> ledger prune -> commit. Every step is
    idempotent, so recover() can roll a prepared transaction forward after a crash or power loss."""
    if not gone: return rows
    ids={r["id"] for r in gone}
    txn={"schema":1,"phase":"prepared","at":now(),"works":[dict(r,displays=shown(ledger,r["image"])) for r in gone]}
    _store(JOURNAL,txn)
    return _apply(txn,rows)
def _apply(txn,rows):
    hist=read_retired()
    for r in txn["works"]:
        hist["works"].setdefault(r["id"],{"key":work_key(r["artist"],r["title"],r.get("year")),"artist":r["artist"],"title":r["title"],"year":r.get("year",""),"source":r.get("source",""),"retired_at":txn["at"],"displays":r.get("displays",MAX_VIEWS),"row":{k:v for k,v in r.items() if k!="displays"}})
    save_retired(hist)
    ids={r["id"] for r in txn["works"]}
    kept=[r for r in rows if r["id"] not in ids]
    publish(kept)
    for r in txn["works"]:
        try:
            src=path(r["id"]+".jpg")
            if src.exists():
                dst=_quarantine(r["id"]);shutil.copyfile(src,dst);src.unlink()
        except (ValueError,OSError): LOG.warning("Retired gallery file not moved: %s",r["id"])
    try:
        import gallery_observations
        gallery_observations.forget([r["image"] for r in txn["works"]])
    except Exception as exc: LOG.warning("Gallery ledger prune deferred: %s",type(exc).__name__)
    _store(JOURNAL,dict(txn,phase="committed"));JOURNAL.unlink(missing_ok=True)
    return kept
def recover():
    """Roll forward an interrupted retirement. Returns True if one was found."""
    try: txn=_load(JOURNAL,None,2_000_000)
    except (ValueError,LedgerUnreadable):
        LOG.warning("Retirement journal unreadable; left in place for review");raise
    if not txn: return False
    if txn.get("phase")=="committed": JOURNAL.unlink(missing_ok=True);return False
    _apply(txn,existing());LOG.warning("Recovered interrupted gallery retirement (%d works)",len(txn["works"]));return True
def restore(ids):
    """Owner-approved reversal: put retired works back on the wall list. History is kept (marked
    restored) and their showing count is preserved, so the three-showings rule still holds."""
    hist=read_retired();rows=existing();back=[]
    for id in ids:
        h=hist["works"].get(id)
        q=_quarantine(id)
        if not h or not h.get("row") or not q.exists(): continue
        shutil.copyfile(q,path(id+".jpg"))
        rows.append(h["row"]);h["restored_at"]=now();back.append(id)
    save_retired(hist);publish(rows);return back
def prune_quarantine(days=QUARANTINE_DAYS):
    if not QUARANTINE.is_dir(): return
    cut=time.time()-days*86400
    for f in QUARANTINE.glob("*.jpg"):
        if f.stat().st_mtime<cut: f.unlink(missing_ok=True)

# ---------------------------------------------------------------- search progress (persistent paging)
def read_progress():
    try:
        d=_load(PROGRESS,None,2_000_000)
        if isinstance(d,dict) and d.get("schema")==1: return d
    except (ValueError,OSError,LedgerUnreadable): LOG.warning("Gallery search progress unreadable; restarting paging (dedupe prevents repeats)")
    return {"schema":1,"cursor":{},"exhausted":{},"cooldown":{}}

# ---------------------------------------------------------------- catalog
def publish(rows,shown_map=None):
    data={"schema":1,"works":rows}
    if shown_map is not None: data["shown"]=shown_map
    else:
        try:
            old=json.loads(path("catalog.json").read_bytes())
            if isinstance(old.get("shown"),dict): data["shown"]=old["shown"]
        except (ValueError,OSError,TypeError): pass
    assets.atomic(path("catalog.json"),json.dumps(data,ensure_ascii=False).encode())
def shown_map(ledger):
    """Household showing counts for every known key, so every kiosk enforces the cap even after
    its own browser storage is cleared."""
    return {k:shown(ledger,k) for k in (ledger or {}) if isinstance(k,str) and shown(ledger,k)>0}

# ---------------------------------------------------------------- replenishment
def replenish(rows,ledger,hist,status,progress,now_s):
    eligible=lambda: [r for r in rows if not STRICT_VIEW_CAP or shown(ledger,r["image"])<MAX_VIEWS]
    target=RESERVE_FILL if STRICT_VIEW_CAP else MAX_WORKS
    if len(eligible()) >= (RESERVE_LOW if STRICT_VIEW_CAP else target) and not status.get("full_scan_due"): return rows
    ids={r["id"] for r in rows}|set(hist["works"])
    keys={work_key(r["artist"],r["title"],r.get("year")) for r in rows}|{h.get("key") for h in hist["works"].values() if h.get("key")}
    hashes={r.get("sha256") for r in rows}|{(h.get("row") or {}).get("sha256") for h in hist["works"].values()}
    counts={}
    for r in eligible(): counts[normalize(r["artist"])]=counts.get(normalize(r["artist"]),0)+1
    pages=0
    for artist in ARTISTS:
        akey=normalize(artist)
        for src in SOURCES:
            if len(eligible())>=target or len(rows)>=MAX_WORKS or pages>=PAGE_BUDGET: break
            if counts.get(akey,0)>=PER_ARTIST: break
            name=src.__name__;ck=name+"|"+akey
            if progress["cooldown"].get(name,0)>now_s: continue
            if ck in progress["exhausted"]:
                if now_s-progress["exhausted"][ck]<RECHECK_EXHAUSTED: continue
                progress["exhausted"].pop(ck);progress["cursor"].pop(ck,None)
            try:
                found,nxt=src(artist,progress["cursor"].get(ck));pages+=1
            except RateLimited as rl:
                progress["cooldown"][name]=now_s+rl.retry_after;status["rate_limited"][name]=rl.retry_after;continue
            except Exception as exc:
                status["errors"]+=1;status["artists"].setdefault(artist,{})[name]={"result":"error","error":type(exc).__name__,"http_status":getattr(exc,"code",None)};continue
            if nxt is None: progress["exhausted"][ck]=now_s;progress["cursor"].pop(ck,None)
            else: progress["cursor"][ck]=nxt
            added=0
            for r in found:
                if not r or r["id"] in ids: continue
                k=work_key(artist,r["title"],r.get("year"))
                if k in keys: status["duplicates"]+=1;continue
                if counts.get(akey,0)>=PER_ARTIST or len(rows)>=MAX_WORKS: break
                try:
                    raw=get(r.pop("remote"),IMAGE_HOSTS,MAX_IMAGE)
                    if not jpeg(raw): raise ValueError("invalid JPEG")
                except RateLimited as rl:
                    progress["cooldown"][name]=now_s+rl.retry_after;break
                except Exception as exc:
                    status["errors"]+=1;continue
                digest=hashlib.sha256(raw).hexdigest()
                if digest in hashes: status["duplicates"]+=1;continue
                r.update(artist=artist,image="/local/horus/curated-gallery/"+r["id"]+".jpg",sha256=digest)
                assets.atomic(path(r["id"]+".jpg"),raw)
                rows.append(r);ids.add(r["id"]);keys.add(k);hashes.add(digest);counts[akey]=counts.get(akey,0)+1
                added+=1;status["added"]+=1
                publish(rows)
            status["artists"].setdefault(artist,{})[name]={"result":"checked","added":added,"cursor":progress["cursor"].get(ck),"exhausted":ck in progress["exhausted"]}
            _store(PROGRESS,progress)
    _store(PROGRESS,progress)
    return rows

# ---------------------------------------------------------------- cycle
def cycle(full=False,now_s=None):
    now_s=now_s or time.time();now_ms=int(now_s*1000)
    prior=read_status()
    status={"phase":"running","last_started":now(),"last_completed":prior.get("last_completed"),"last_full_scan":prior.get("last_full_scan"),"added":0,"retired":0,"duplicates":0,"errors":0,"artists":{},"rate_limited":{},"full_scan_due":full}
    save_status(status)
    try:
        if STRICT_VIEW_CAP:
            recover()
            hist=read_retired()
            if hist.get("restored_from_backup"): status["retired_history"]="restored_from_backup"
            ledger=_ledger()
        else:
            # No cap enforcement, deletion, quarantine cleanup or dependency on display counts.
            # Do not silently discard an older interrupted retirement journal.
            if _safe(JOURNAL).exists():
                raise LedgerUnreadable("pending retirement journal requires inspection")
            hist={"schema":2,"works":{}}
            ledger={}
    except LedgerUnreadable as exc:
        # Fail closed: no retirement and no fetching (could otherwise re-fetch a retired work).
        status.update(phase="blocked",blocked=str(exc),last_completed=prior.get("last_completed"));save_status(status)
        LOG.warning("Gallery curator blocked: %s",exc);return status
    rows=existing()
    gone=select_retirements(rows,ledger,now_ms) if STRICT_VIEW_CAP else []
    if gone:
        rows=retire(rows,gone,ledger);status["retired"]=len(gone)
        LOG.warning("Gallery retired %d works after %d showings",len(gone),MAX_VIEWS)
        hist=read_retired()
    progress=read_progress()
    rows=replenish(rows,ledger,hist,status,progress,now_s)
    publish(rows,shown_map(ledger))
    if STRICT_VIEW_CAP:
        try:
            import gallery_observations
            gallery_observations.prune({r["image"] for r in rows})
        except Exception: pass
        prune_quarantine()
    eligible=sum(1 for r in rows if not STRICT_VIEW_CAP or shown(ledger,r["image"])<MAX_VIEWS)
    status.update(cached=len(rows),eligible=eligible,
                  reserve_days=round(eligible*MAX_VIEWS/SHOWINGS_PER_DAY,1) if STRICT_VIEW_CAP else None,
                  view_cap_enabled=STRICT_VIEW_CAP, catalog_full=len(rows)>=MAX_WORKS,
                  pool_low=eligible<RESERVE_LOW,exhausted_sources=len(progress["exhausted"]),
                  phase="completed_with_errors" if status["errors"] else "completed",last_completed=now())
    if full: status["last_full_scan"]=now()
    save_status(status)
    return status
def refresh():
    return cycle(full=True)
def run():
    last_full=0
    while True:
        try:
            full=time.time()-last_full>=INTERVAL
            cycle(full=full)
            if full: last_full=time.time()
        except Exception as e:
            LOG.warning("Gallery cycle deferred: %s",type(e).__name__)
            try:
                status=read_status();status.update(phase="failed",last_failure=now(),error=type(e).__name__);save_status(status)
            except Exception: LOG.warning("Gallery status unavailable")
        time.sleep(CYCLE)
def start():
    threading.Thread(target=run,name="horus-gallery-curator",daemon=True).start()
