import re, time, threading, csv, io, json
from urllib.parse import urlparse, urljoin
from concurrent.futures import ThreadPoolExecutor, as_completed
from flask import Flask, request, jsonify, render_template_string, send_file
import requests
from bs4 import BeautifulSoup

app = Flask(__name__)
USER_AGENT = "LocalBusinessResearchTool/1.0 (personal desktop research)"
OVERPASS_URLS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
EMAIL_RE = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\\.[A-Z]{2,}", re.I)
PHONE_RE = re.compile(r"(?<!\\w)(?:\\+?\\d[\\d\\s().-]{7,}\\d)(?!\\w)")
_jobs = {}
_jobs_lock = threading.Lock()
_robots_cache = {}
_robots_lock = threading.Lock()

def clean_phone(value):
    value = re.sub(r"[^0-9+]", "", value or "")
    return value if len(re.sub(r"\\D", "", value)) >= 8 else ""

def norm(value):
    return re.sub(r"\\W+", "", (value or "").lower())

def normalize_url(url):
    url = (url or "").strip()
    if not url:
        return ""
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url

def geocode(location):
    r = requests.get(NOMINATIM_URL, params={"q": location, "format": "jsonv2", "limit": 1},
                     headers={"User-Agent": USER_AGENT}, timeout=30)
    r.raise_for_status()
    data = r.json()
    if not data:
        raise ValueError("Location nahi mili. City/area ka naam detail mein likhein.")
    return float(data[0]["lat"]), float(data[0]["lon"]), data[0].get("display_name", location)

def collect_osm(keyword, location, limit, radius, log):
    lat, lon, resolved = geocode(location)
    log(f"Location found: {resolved}")
    query = f"""
[out:json][timeout:90];
(
  nwr(around:{radius},{lat},{lon})[name];
);
out center tags {limit};
"""
    log("OpenStreetMap se data collect ho raha hai...")
    elements = None
    errors = []
    for endpoint in OVERPASS_URLS:
        try:
            r = requests.post(endpoint, data={"data": query},
                              headers={"User-Agent": USER_AGENT}, timeout=(15, 120))
            r.raise_for_status()
            elements = r.json().get("elements", [])
            log(f"Data source connected: {urlparse(endpoint).netloc}")
            break
        except requests.RequestException as exc:
            errors.append(f"{urlparse(endpoint).netloc}: {exc}")
        except ValueError as exc:
            errors.append(f"{urlparse(endpoint).netloc}: invalid API response ({exc})")
    if elements is None:
        raise RuntimeError(
            "Render server kisi bhi OpenStreetMap Overpass server se connect nahi kar paaya. "
            "Thodi der baad retry karein. Details: " + " | ".join(errors)
        )
    kw = keyword.strip().lower()
    rows = []
    for el in elements:
        tags = el.get("tags", {})
        name = tags.get("name", "")
        searchable = " ".join([name] + [str(v) for k, v in tags.items() if k in (
            "amenity", "shop", "office", "craft", "tourism", "healthcare", "leisure",
            "building", "brand", "description"
        )]).lower()
        business_tags = any(k in tags for k in ("shop", "office", "amenity", "craft", "tourism", "healthcare", "leisure"))
        if kw and kw not in searchable and not business_tags:
            continue
        if not name:
            continue
        center = el.get("center", {})
        plat, plon = el.get("lat", center.get("lat")), el.get("lon", center.get("lon"))
        address_parts = [tags.get("addr:housenumber", ""), tags.get("addr:street", ""),
                         tags.get("addr:suburb", ""), tags.get("addr:city", tags.get("addr:town", tags.get("addr:village", ""))),
                         tags.get("addr:state", ""), tags.get("addr:postcode", "")]
        address = ", ".join(x for x in address_parts if x)
        if not address and plat is not None and plon is not None:
            address = f"Coordinates: {plat}, {plon}"
        website = tags.get("website") or tags.get("contact:website") or tags.get("url", "")
        phone = tags.get("phone") or tags.get("contact:phone", "")
        email = tags.get("email") or tags.get("contact:email", "")
        typ, oid = el.get("type", "node"), el.get("id", "")
        rows.append({
            "Business Name": name, "Phone Number": phone, "Email Address": email,
            "Website": website, "Business Address": address,
            "Map Link": f"https://www.openstreetmap.org/{typ}/{oid}",
            "Source": "OpenStreetMap", "Email Source URL": "", "Phone Source URL": ""
        })
        if len(rows) >= limit:
            break
    return rows

def robots_allowed(url, target):
    try:
        p = urlparse(url)
        host = f"{p.scheme}://{p.netloc}"
        with _robots_lock:
            cached = _robots_cache.get(host)
        if cached is None:
            from urllib.robotparser import RobotFileParser
            rp = RobotFileParser()
            rp.set_url(host + "/robots.txt")
            try:
                rp.read()
            except Exception:
                return False
            with _robots_lock:
                _robots_cache[host] = rp
            cached = rp
        return cached.can_fetch(USER_AGENT, target)
    except Exception:
        return False

def scan_page(session, page, base_url):
    if not robots_allowed(base_url, page):
        return set(), set(), ""
    try:
        resp = session.get(page, timeout=(5, 12), allow_redirects=True)
        if resp.status_code in (403, 429) or resp.status_code >= 400:
            return set(), set(), ""
        if "text/html" not in resp.headers.get("Content-Type", ""):
            return set(), set(), ""
        soup = BeautifulSoup(resp.text[:1_500_000], "html.parser")
        txt = soup.get_text(" ", strip=True)
        emails = set(EMAIL_RE.findall(resp.text)) | set(EMAIL_RE.findall(txt))
        emails = {e.strip(".,;:()[]{}<>").lower() for e in emails}
        phones = {clean_phone(x) for x in PHONE_RE.findall(txt)}
        phones.discard("")
        return emails, phones, resp.url
    except requests.RequestException:
        return set(), set(), ""

def scan_website(url):
    url = normalize_url(url)
    if not url or not urlparse(url).netloc:
        return "", "", ""
    pages = list(dict.fromkeys([url, urljoin(url, "/contact"), urljoin(url, "/contact-us"),
                                urljoin(url, "/about"), urljoin(url, "/about-us")]))
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    emails, phones = set(), set()
    email_source = phone_source = ""
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(scan_page, session, p, url) for p in pages]
        for f in as_completed(futures):
            es, ps, source = f.result()
            if es and not email_source: email_source = source
            if ps and not phone_source: phone_source = source
            emails.update(es); phones.update(ps)
    session.close()
    return "; ".join(sorted(emails)), "; ".join(sorted(phones)), email_source or phone_source

def dedupe(rows):
    result, seen = [], set()
    for row in rows:
        website = norm(urlparse(normalize_url(row.get("Website", ""))).netloc)
        phone = norm(row.get("Phone Number", ""))
        name_addr = norm(row.get("Business Name", "") + row.get("Business Address", ""))
        key = website or phone or name_addr
        if key and key not in seen:
            seen.add(key); result.append(row)
    return result

def set_job(job_id, **kwargs):
    with _jobs_lock:
        _jobs[job_id].update(kwargs)

def worker(job_id, keyword, location, limit, radius, do_scan):
    def log(msg):
        with _jobs_lock:
            _jobs[job_id]["logs"].append(msg)
    try:
        rows = collect_osm(keyword, location, limit, radius, log)
        log(f"{len(rows)} raw records mile.")
        if do_scan and rows:
            sites = [(i, row) for i, row in enumerate(rows) if row.get("Website")]
            total, done = len(sites), 0
            log(f"{total} websites scan queue mein hain; maximum 10 parallel.")
            with ThreadPoolExecutor(max_workers=10) as pool:
                fmap = {pool.submit(scan_website, row["Website"]): row for _, row in sites}
                for fut in as_completed(fmap):
                    row = fmap[fut]
                    try: email, phone, source = fut.result()
                    except Exception: email, phone, source = "", "", ""
                    if email:
                        row["Email Address"] = "; ".join(sorted(set((row.get("Email Address","") + "; " + email).strip("; ").split("; "))))
                        row["Email Source URL"] = source
                    if phone and not row.get("Phone Number"):
                        row["Phone Number"] = phone
                        row["Phone Source URL"] = source
                    done += 1
                    set_job(job_id, progress=f"Website scan: {done}/{total}")
        rows = dedupe(rows)
        with _jobs_lock:
            _jobs[job_id].update(status="done", rows=rows, progress=f"Complete: {len(rows)} unique records", logs=_jobs[job_id]["logs"] + ["Duplicate removal complete."])
    except Exception as e:
        with _jobs_lock:
            _jobs[job_id].update(status="error", error=str(e), progress="Error")

HTML = r"""
<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Business Data Scraper</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f4f6fa;color:#172033;font:15px Arial,sans-serif}
.wrap{max-width:1180px;margin:32px auto;padding:0 18px}.head{display:flex;align-items:center;gap:12px;margin-bottom:22px}
.logo{background:#172b4d;color:white;border-radius:13px;padding:13px;font-size:22px}.head h1{margin:0;font-size:25px}.sub{color:#65718a;margin-top:5px}
.card{background:white;border:1px solid #e1e6ef;border-radius:16px;padding:22px;margin-bottom:18px;box-shadow:0 5px 20px #16233a08}
.grid{display:grid;grid-template-columns:2fr 2fr 1fr 1fr;gap:14px}label{display:block;font-size:13px;font-weight:bold;margin-bottom:7px;color:#47536a}
input,select{width:100%;padding:12px;border:1px solid #cfd7e4;border-radius:9px;font-size:15px;background:white}
.check{display:flex;align-items:center;gap:9px;margin-top:16px;color:#47536a}.check input{width:auto}
button{border:0;border-radius:9px;background:#1d4ed8;color:white;padding:12px 19px;font-weight:bold;cursor:pointer}
button:disabled{opacity:.45;cursor:not-allowed}.actions{display:flex;gap:10px;align-items:center;margin-top:18px;flex-wrap:wrap}
.secondary{background:#e9eef8;color:#1d355f}.status{font-weight:bold;margin:12px 0 8px}.bar{height:8px;background:#e8edf5;border-radius:99px;overflow:hidden}.fill{height:100%;width:0;background:#2563eb;transition:width .3s}
.log{background:#101827;color:#d8e2f5;padding:12px;border-radius:10px;height:120px;overflow:auto;font:12px Consolas,monospace;white-space:pre-wrap}
.tablewrap{overflow:auto}table{border-collapse:collapse;width:100%;min-width:850px;font-size:13px}th,td{text-align:left;border-bottom:1px solid #edf0f5;padding:10px}th{background:#f7f9fc;position:sticky;top:0}
.note{font-size:12px;color:#65718a;line-height:1.5}.pill{display:inline-block;padding:5px 9px;background:#e7f7ed;color:#14723c;border-radius:99px;font-size:12px}
@media(max-width:760px){.grid{grid-template-columns:1fr 1fr}.wrap{margin:18px auto}.head h1{font-size:21px}}
@media(max-width:480px){.grid{grid-template-columns:1fr}.actions button{width:100%}}
</style></head><body><div class="wrap">
<div class="head"><div class="logo">BD</div><div><h1>Business Data Scraper</h1><div class="sub">Browser version · Runs locally on your computer</div></div></div>
<div class="card"><h2 style="margin:0 0 18px">Find businesses</h2>
<div class="grid">
<div><label>Keyword</label><input id="keyword" value="real estate agents" placeholder="e.g. dentists"></div>
<div><label>Location</label><input id="location" value="Dehradun, Uttarakhand, India" placeholder="e.g. Dehradun"></div>
<div><label>Records target</label><select id="limit"><option>100</option><option>250</option><option selected>500</option><option>1000</option></select></div>
<div><label>Radius</label><select id="radius"><option value="5000">5 km</option><option value="10000">10 km</option><option value="15000" selected>15 km</option><option value="25000">25 km</option></select></div>
</div>
<label class="check"><input type="checkbox" id="scan" checked> Scan business websites for public contact details (up to 10 sites at once)</label>
<div class="actions"><button id="start" onclick="startJob()">Start Collection</button><button class="secondary" onclick="downloadFile('csv')" id="csv" disabled>Export CSV</button><button class="secondary" onclick="downloadFile('xlsx')" id="xlsx" disabled>Export Excel</button></div>
<p class="note">Data source: OpenStreetMap. Google Maps / Google Search are not scraped. Results depend on local data coverage. Website scanning respects robots.txt and may skip sites that disallow automated access.</p>
</div>
<div class="card"><div style="display:flex;justify-content:space-between;gap:10px;align-items:center"><h3 style="margin:0">Collection status</h3><span class="pill" id="count">0 records</span></div>
<div class="status" id="status">Ready to start</div><div class="bar"><div class="fill" id="fill"></div></div>
<div class="log" id="logs" style="margin-top:14px">Waiting for your search...</div></div>
<div class="card"><h3 style="margin:0 0 14px">Business results preview</h3><div class="tablewrap"><table><thead><tr><th>Business Name</th><th>Phone</th><th>Email</th><th>Website</th><th>Address</th></tr></thead><tbody id="tbody"><tr><td colspan="5" class="note">No results yet.</td></tr></tbody></table></div></div>
</div>
<script>
let currentJob=null, records=[];
async function startJob(){
 const btn=document.getElementById('start'); btn.disabled=true;
 document.getElementById('logs').textContent='Starting...';
 document.getElementById('tbody').innerHTML='<tr><td colspan="5">Collecting data...</td></tr>';
 document.getElementById('csv').disabled=true;document.getElementById('xlsx').disabled=true;
 try{
  const r=await fetch('/api/start',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
   keyword:document.getElementById('keyword').value,location:document.getElementById('location').value,
   limit:document.getElementById('limit').value,radius:document.getElementById('radius').value,
   scan:document.getElementById('scan').checked})});
  const d=await r.json();if(!r.ok)throw new Error(d.error||'Could not start');currentJob=d.job_id;poll();
 }catch(e){alert(e.message);btn.disabled=false;}
}
async function poll(){
 if(!currentJob)return;
 try{
  const r=await fetch('/api/status/'+currentJob);const d=await r.json();
  document.getElementById('status').textContent=d.progress||d.status;
  document.getElementById('logs').textContent=(d.logs||[]).join('\\n');
  document.getElementById('count').textContent=(d.rows||[]).length+' records';
  if(d.status==='done'){
   records=d.rows||[];renderRows();document.getElementById('start').disabled=false;
   document.getElementById('csv').disabled=!records.length;document.getElementById('xlsx').disabled=!records.length;
   document.getElementById('fill').style.width='100%';return;
  }
  if(d.status==='error'){alert(d.error||'Error');document.getElementById('start').disabled=false;return;}
  document.getElementById('fill').style.width='65%';setTimeout(poll,1200);
 }catch(e){document.getElementById('status').textContent='Connection issue: '+e.message;document.getElementById('start').disabled=false;}
}
function renderRows(){
 const body=document.getElementById('tbody');body.innerHTML='';
 records.slice(0,300).forEach(x=>{let tr=document.createElement('tr');
  ['Business Name','Phone Number','Email Address','Website','Business Address'].forEach(k=>{let td=document.createElement('td');td.textContent=x[k]||'';tr.appendChild(td)});
  body.appendChild(tr);
 });
}
function downloadFile(kind){if(!currentJob)return;window.location='/api/export/'+currentJob+'/'+kind;}
</script></body></html>
"""

@app.route("/")
def home():
    return render_template_string(HTML)

@app.route("/api/start", methods=["POST"])
def start():
    data = request.get_json(force=True)
    keyword, location = (data.get("keyword") or "").strip(), (data.get("location") or "").strip()
    if not keyword or not location:
        return jsonify(error="Keyword aur location dono bharna zaroori hai."), 400
    try:
        limit = min(max(int(data.get("limit", 500)), 1), 1000)
        radius = min(max(int(data.get("radius", 15000)), 1000), 50000)
    except ValueError:
        return jsonify(error="Record target ya radius sahi nahi hai."), 400
    import uuid
    jid = uuid.uuid4().hex
    with _jobs_lock:
        _jobs[jid] = {"status":"running","progress":"Starting collection","rows":[],"logs":[]}
    threading.Thread(target=worker, args=(jid, keyword, location, limit, radius, bool(data.get("scan"))), daemon=True).start()
    return jsonify(job_id=jid)

@app.route("/api/status/<jid>")
def status(jid):
    with _jobs_lock:
        job = _jobs.get(jid)
        if not job: return jsonify(error="Job not found"), 404
        return jsonify(job)

@app.route("/api/export/<jid>/<kind>")
def export(jid, kind):
    with _jobs_lock:
        job = _jobs.get(jid)
        if not job or job.get("status") != "done":
            return "Export unavailable", 404
        rows = list(job["rows"])
    fields = ["Business Name","Phone Number","Email Address","Website","Business Address","Map Link","Source","Email Source URL","Phone Source URL"]
    if kind == "csv":
        s = io.StringIO()
        w = csv.DictWriter(s, fieldnames=fields); w.writeheader(); w.writerows(rows)
        return send_file(io.BytesIO(s.getvalue().encode("utf-8-sig")), mimetype="text/csv",
                         as_attachment=True, download_name="business_data.csv")
    if kind == "xlsx":
        from openpyxl import Workbook
        wb=Workbook(); ws=wb.active; ws.title="Businesses"; ws.append(fields)
        for row in rows: ws.append([row.get(k,"") for k in fields])
        ws.freeze_panes="A2"; ws.auto_filter.ref=ws.dimensions
        out=io.BytesIO(); wb.save(out); out.seek(0)
        return send_file(out, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                         as_attachment=True, download_name="business_data.xlsx")
    return "Unknown export type", 400

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False, threaded=True)
