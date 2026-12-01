"""Autonomous, bounded museum open-access curator. No user credentials or scraping."""
import json, logging, re, time, unicodedata, hashlib, threading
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
MAX_WORKS=120
PER_ARTIST=4
INTERVAL=86400
# Owner rule: no curated work is shown more than MAX_VIEWS times. After its last allowed showing it is
# retired (file + catalog entry removed), remembered so it is never fetched again, and the next scan
# replaces it. The kiosk applies the same cap between scans (horus-security-kiosk galleryEligible).
MAX_VIEWS=3
RETIRED=Path("/data/horus-gallery-retired.json")
MAX_RETIRED=20000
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
    for _ in range(4):
        req=Request(url,headers={"User-Agent":"HORUS-Living-Gallery/1.1 (private museum display)","Accept":"*/*"})
        try:
            with OPENER.open(req,timeout=12) as r:
                b=r.read(limit+1)
            break
        except HTTPError as exc:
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
def aic(artist):
    fields="id,title,artist_title,date_display,artwork_type_title,medium_display,credit_line,is_public_domain,image_id"
    response=query("https://api.artic.edu/api/v1/artworks/search",q=artist,fields=fields,limit=24)
    base=response.get("config",{}).get("iiif_url") or "https://www.artic.edu/iiif/2"
    if not safe_url(base,IMAGE_HOSTS): raise ValueError("unapproved IIIF endpoint")
    for x in response.get("data",[]):
        if x.get("is_public_domain") is not True or not matches(x.get("artist_title"),artist): continue
        img=x.get("image_id") or ""
        if not re.fullmatch(r"[a-fA-F0-9-]{36}",img): continue
        yield record("aic",x["id"],x["artist_title"],x.get("title"),x.get("date_display"),x.get("artwork_type_title"),x.get("credit_line"),"https://www.artic.edu/artworks/"+str(x["id"]),base.rstrip("/")+"/"+img+"/full/843,/0/default.jpg")
def cma(artist):
    for x in query("https://openaccess-api.clevelandart.org/api/artworks",artists=artist,cc0=1,has_image=1,limit=24).get("data",[]):
        creators=x.get("creators") or []
        names=[str(y.get("description","")).split(" (")[0] for y in creators if y.get("role") in ("artist","Artist","painter","Painter","printmaker","Printmaker",None)]
        if x.get("share_license_status")!="CC0" or not any(matches(n,artist) for n in names): continue
        img=((x.get("images") or {}).get("web") or {}).get("url","")
        yield record("cma",x["id"],artist,x.get("title"),x.get("creation_date"),x.get("type"),x.get("creditline"),"https://www.clevelandart.org/art/"+str(x.get("accession_number","")),img)
def met(artist):
    params=dict(q=artist,hasImages="true",artistOrCulture="true")
    try: result=query("https://collectionapi.metmuseum.org/public/collection/v1.1/search",**params)
    except HTTPError as exc:
        if exc.code not in (404,410): raise
        result=query("https://collectionapi.metmuseum.org/public/collection/v1/search",**params)
    for id in (result.get("objectIDs") or [])[:12]:
        if not isinstance(id,int): continue
        x=obj("https://collectionapi.metmuseum.org/public/collection/v1/objects/"+str(id))
        if x.get("isPublicDomain") is not True or not matches(x.get("artistDisplayName"),artist): continue
        yield record("met",id,x["artistDisplayName"],x.get("title"),x.get("objectDate"),x.get("classification") or x.get("objectName"),x.get("creditLine"),"https://www.metmuseum.org/art/collection/search/"+str(id),x.get("primaryImageSmall") or x.get("primaryImage") or "")
def path(name):
    if not re.fullmatch(r"(?:[a-z]+-[0-9]+\.jpg|catalog\.json)",name): raise ValueError("bad local name")
    p=ROOT/name
    if not ROOT.parent.is_dir() or any(x.is_symlink() for x in (p,*p.parents)): raise ValueError("unsafe gallery path")
    return p
def existing():
    p=path("catalog.json")
    if not p.is_file() or p.stat().st_size>300000: return []
    try:
        rows=json.loads(p.read_bytes()).get("works",[])
        return [r for r in rows if re.fullmatch(r"[a-z]+-[0-9]+",r["id"]) and path(r["id"]+".jpg").is_file() and path(r["id"]+".jpg").stat().st_size<=MAX_IMAGE and hashlib.sha256(path(r["id"]+".jpg").read_bytes()).hexdigest()==r.get("sha256")]
    except (ValueError,KeyError,TypeError,OSError): return []
def jpeg(raw):
    return len(raw)>1024 and raw[:3]==b"\xff\xd8\xff" and raw.endswith(b"\xff\xd9")
def now():
    return datetime.now(timezone.utc).isoformat()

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

def read_retired():
    try:
        if RETIRED.is_symlink(): raise ValueError("unsafe retired path")
        if not RETIRED.exists() or RETIRED.stat().st_size>4_000_000: return {"ids":[],"works":[]}
        data=json.loads(RETIRED.read_text())
        return {"ids":[str(x) for x in data.get("ids",[])][-MAX_RETIRED:],"works":[str(x) for x in data.get("works",[])][-MAX_RETIRED:]}
    except (OSError,ValueError,TypeError,AttributeError):
        return {"ids":[],"works":[]}

def save_retired(retired):
    if RETIRED.is_symlink(): raise ValueError("unsafe retired path")
    assets.atomic(RETIRED,json.dumps({"schema":1,"ids":retired["ids"][-MAX_RETIRED:],"works":retired["works"][-MAX_RETIRED:]}).encode(),0o600)

def retire_overshown(rows,ledger,retired):
    """Split rows into (kept, retired_rows) using the household display ledger. Pure apart from deletes."""
    keep,gone=[],[]
    for r in rows:
        shown=((ledger or {}).get(r.get("image"),{}) or {}).get("displays",0)
        (gone if isinstance(shown,int) and shown>=MAX_VIEWS else keep).append(r)
    for r in gone:
        retired["ids"].append(r["id"]);retired["works"].append(normalize(r["artist"])+"|"+normalize(r["title"]))
    return keep,gone

def refresh():
    rows=existing()
    prior=read_status()
    status={"phase":"running","last_started":now(),"last_completed":prior.get("last_completed"),"cached":len(rows),"added":0,"retired":0,"artists":{},"errors":0}
    save_status(status)
    retired=read_retired()
    try:
        import gallery_observations
        ledger=gallery_observations.read()
    except Exception as exc:
        ledger={};LOG.warning("Gallery display ledger unavailable; nothing retired this scan: %s",type(exc).__name__)
    rows,gone=retire_overshown(rows,ledger,retired)
    if gone:
        save_retired(retired)
        publish(rows)
        for r in gone:
            try: path(r["id"]+".jpg").unlink(missing_ok=True)
            except (ValueError,OSError): LOG.warning("Retired gallery file not removed: %s",r["id"])
        try:
            import gallery_observations
            gallery_observations.forget([r["image"] for r in gone])
        except Exception as exc: LOG.warning("Gallery ledger prune deferred: %s",type(exc).__name__)
        status["retired"]=len(gone)
        LOG.warning("Gallery retired %d works shown %d times",len(gone),MAX_VIEWS)
    LOG.warning("Autonomous gallery scan started: %d verified cached works",len(rows))
    ids={r["id"] for r in rows}|set(retired["ids"])
    seen={(normalize(r["artist"]),normalize(r["title"])) for r in rows}|{tuple(w.split("|",1)) for w in retired["works"] if "|" in w}
    counts={}
    for r in rows: counts[normalize(r["artist"])]=counts.get(normalize(r["artist"]),0)+1
    # Source preference: high relevance from the 40-person roster; no random unrelated artists.
    for artist in ARTISTS:
        if len(rows)>=MAX_WORKS: break
        key=normalize(artist)
        detail={"cached":counts.get(key,0),"sources":{}}
        status["artists"][artist]=detail
        for source in (aic,cma,met):
            if counts.get(key,0)>=PER_ARTIST or len(rows)>=MAX_WORKS: break
            try:
                found=0
                for r in source(artist):
                    if not r or r["id"] in ids or (normalize(r["artist"]),normalize(r["title"])) in seen: continue
                    try:
                        raw=get(r.pop("remote"),IMAGE_HOSTS,MAX_IMAGE)
                        if not jpeg(raw): raise ValueError("invalid JPEG")
                    except Exception as exc:
                        status["errors"]+=1
                        detail.setdefault("image_errors",[]).append({"id":r["id"],"error":type(exc).__name__,"http_status":getattr(exc,"code",None)})
                        continue
                    r["artist"]=artist
                    r["image"]="/local/horus/curated-gallery/"+r["id"]+".jpg"
                    r["sha256"]=hashlib.sha256(raw).hexdigest()
                    assets.atomic(path(r["id"]+".jpg"),raw)
                    rows.append(r);ids.add(r["id"]);seen.add((key,normalize(r["title"])));counts[key]=counts.get(key,0)+1
                    found+=1;status["added"]+=1
                    publish(rows)
                    if counts[key]>=PER_ARTIST or len(rows)>=MAX_WORKS: break
                detail["sources"][source.__name__]={"result":"checked","added":found}
            except Exception as e:
                detail["sources"][source.__name__]={"result":"error","error":type(e).__name__,"http_status":getattr(e,"code",None)}
                status["errors"]+=1
                LOG.info("Gallery source unavailable for %s: %s",artist,type(e).__name__)
            finally:
                detail["cached"]=counts.get(key,0);status["cached"]=len(rows);save_status(status)
    publish(rows)
    # When every roster artist has run out of unseen open-access works the catalog shrinks; the kiosk then
    # falls back to its least-shown pieces rather than a blank wall, and status says so.
    status["pool_low"]=len(rows)<MAX_WORKS//4
    status.update(phase="completed_with_errors" if status["errors"] else "completed",last_completed=now(),cached=len(rows))
    save_status(status)
    LOG.warning("Autonomous gallery refresh completed: %d cached, %d added, %d source errors",len(rows),status["added"],status["errors"])
def publish(rows):
    assets.atomic(path("catalog.json"),json.dumps({"schema":1,"works":rows},ensure_ascii=False).encode())
def run():
    while True:
        try: refresh()
        except Exception as e:
            LOG.warning("Gallery refresh deferred: %s",type(e).__name__)
            try:
                status=read_status();status.update(phase="failed",last_failure=now(),error=type(e).__name__);save_status(status)
            except Exception: LOG.warning("Gallery status unavailable")
        time.sleep(INTERVAL)
def start():
    threading.Thread(target=run,name="horus-gallery-curator",daemon=True).start()
