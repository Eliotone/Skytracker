#!/usr/bin/env python3
"""Skytracker. Run:  python skytracker.py   (personal, non-commercial use)"""
import json, os, re, time, threading, webbrowser, urllib.request, urllib.parse
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

HOSTED = "PORT" in os.environ  # web hosts set PORT
PORT = int(os.getenv("PORT", 8765))
CID, SECRET = os.getenv("OPENSKY_ID"), os.getenv("OPENSKY_SECRET")  # optional, free account
cache, lock, token = {}, threading.Lock(), [None, 0]

def get(url, headers=None, data=None):
    h = {"User-Agent": "Skytracker-personal/1.0", **(headers or {})}
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=h), timeout=12) as r:
        return r.read()

SOURCES = ["https://opendata.adsb.fi/api", "https://api.adsb.lol", "https://api.airplanes.live"]
cool, last, locks = {}, {}, {}

def fetch(path):
    if path == "/world" or path.startswith("/track/"):
        h = {}
        if CID and SECRET:
            if time.time() > token[1]:
                body = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": CID, "client_secret": SECRET}).encode()
                j = json.loads(get("https://auth.opensky-network.org/auth/realms/opensky-network/protocol/openid-connect/token", data=body))
                token[:] = [j["access_token"], time.time() + j["expires_in"] - 60]
            h = {"Authorization": "Bearer " + token[0]}
        q = "states/all?extended=1" if path == "/world" else "tracks/all?time=0&icao24=" + path[7:].lower()
        return get("https://opensky-network.org/api/" + q, h)
    if path == "/airports":
        import csv, io
        rows = csv.DictReader(io.StringIO(get("https://davidmegginson.github.io/ourairports-data/airports.csv").decode("utf-8")))
        return json.dumps([[r["iata_code"] or r["ident"], r["municipality"] or r["name"], float(r["latitude_deg"]), float(r["longitude_deg"]), r["type"] == "large_airport", r["name"], r["ident"]]
                           for r in rows if r["type"] in ("large_airport", "medium_airport")]).encode()
    if path.startswith("/plan/"):
        key, saved = os.getenv("AIRLABS_KEY"), os.path.join(os.path.dirname(os.path.abspath(__file__)), "airlabs_key.txt")
        if not key and os.path.exists(saved):
            with open(saved, encoding="utf-8-sig") as fh:
                key = fh.read().strip()
        if not key:
            return b'{"nokey": true}'
        return get("https://airlabs.co/api/v9/flight?" + urllib.parse.urlencode({"flight_icao": path[6:], "api_key": key}))
    if path.startswith("/route/"):
        cs, out = path[7:], {}
        for key, url in (("vrs", f"https://vrs-standing-data.adsb.lol/routes/{cs[:2]}/{cs}.json"), ("db", "https://api.adsbdb.com/v0/callsign/" + cs)):
            try:
                out[key] = json.loads(get(url))
            except Exception as e:
                print(key, cs, e)
        return json.dumps(out).encode()
    if path.startswith("/acinfo/"):
        return get("https://airport-data.com/api/ac_info.json?m=" + path[8:])
    if path.startswith("/photos/"):
        return get("https://airport-data.com/api/ac_thumb.json?n=8&m=" + path[8:])
    errors = []
    for base in sorted(SOURCES, key=lambda b: last.get(b, 0)):  # spread the load
        if time.time() < cool.get(base, 0):
            continue
        p = path
        if "adsb.fi" in base:
            p = re.sub(r"/point/([^/]+)/([^/]+)/([^/]+)", r"/lat/\1/lon/\2/dist/\3", p).replace("/squawk/", "/sqk/")
        with lock:  # at most one request per second to each source
            wait = max(0, last.get(base, 0) + 1.05 - time.time())
            last[base] = time.time() + wait
        time.sleep(wait)
        try:
            return get(base + p)
        except Exception as e:
            cool[base] = time.time() + (60 if getattr(e, "code", 0) in (403, 429) else 10)
            errors.append(f"{base.split('//')[1]}: {e}")
    raise RuntimeError("; ".join(errors) or "all sources are cooling down, retrying shortly")

class App(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, code, body, kind="application/json", age=0):
        try:
            self.send_response(code)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("X-Age", str(int(age)))
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:
            pass
    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()
    def do_GET(self):
        if len(cache) > 3000:
            cache.clear()
        p = self.path.split("?")[0]
        if p == "/":
            return self.send(200, PAGE.encode(), "text/html")
        if not re.fullmatch(r"/world|/airports|/(route|plan)/[A-Z0-9]{3,8}|/(photos|acinfo|track)/[0-9A-Fa-f]{6}|/v2/(mil|(point|hex|callsign|squawk)/[\w.\-/]+)", p):
            return self.send(404, b"{}")
        with locks.setdefault(p, threading.Lock()):  # one slow request no longer blocks the others
            ttl = (90 if CID else 120) if p == "/world" else 86400 if p == "/airports" else 600 if p.startswith("/route") else 3600 if p.startswith("/plan") else 3600 if p.startswith(("/photos", "/acinfo")) else 300 if p.startswith("/track") else 0.9
            old = cache.get(p)
            if (not old or time.time() - old[0] > ttl) and time.time() >= cool.get(p, 0):
                try:
                    old = cache[p] = (time.time(), fetch(p))
                except Exception as e:
                    print(p, e)
                    wait = e.headers.get("X-Rate-Limit-Retry-After-Seconds") if hasattr(e, "headers") else None
                    cool[p] = time.time() + int(wait or (60 if p == "/world" else 3))
                    cache.setdefault("err" + p, str(e))
                    cache["err" + p] = str(e)
        if old:
            return self.send(200, old[1], age=time.time() - old[0])
        self.send(502, json.dumps({"error": cache.get("err" + p, "no data yet")}).encode())

PAGE = r'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Skytracker</title>
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.css">
<script src="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js"></script>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap">
<style>
*{box-sizing:border-box}html,body{margin:0;height:100%}
body{font:13px Arial,sans-serif;display:flex;background:#fff;color:#111}
#map{flex:1;position:relative}
#side{width:420px;display:flex;flex-direction:column;border-left:2px solid #00596b}
.bar{background:#00596b;color:#fff;padding:7px;display:flex;flex-wrap:wrap;gap:4px;align-items:center}
input,button{font:inherit;padding:4px 7px;border:1px solid #8aa;border-radius:3px}
button{background:#dfeef0;color:#003b47;cursor:pointer}
#scroll{overflow:auto;flex:1}
table{width:100%;border-collapse:collapse}td,th{padding:3px 6px;text-align:left;border-bottom:1px solid #ddd}
th{position:sticky;top:0;background:#dfeef0;cursor:pointer}tr[data-h]{cursor:pointer}
#info{position:absolute;z-index:1000;left:14px;top:14px;bottom:54px;width:372px;overflow:auto;scrollbar-width:thin;background:#f3f5f8;color:#0d1b2e;border-radius:18px;box-shadow:0 16px 48px #04122859;font:13px/1.45 Inter,system-ui,sans-serif}
#info:empty{display:none}#info button{font-family:inherit}#info button:focus-visible{outline:3px solid #f5a623}
.hd{position:sticky;top:0;z-index:2;background:#0b1f3a;color:#fff;padding:16px 18px;display:flex;justify-content:space-between;align-items:flex-start;gap:10px}
.hd h2{margin:0;font-size:26px;font-weight:700;letter-spacing:-.02em}.hd span{color:#a9bbd6}
#info .hd button{width:32px;height:32px;border:0;border-radius:50%;background:#ffffff1f;color:#fff;font-size:20px;line-height:1}
.gal{position:relative;background:#0b1f3a;color:#a9bbd6;text-align:center;font-size:11px;padding-bottom:2px}.gal p{margin:0;padding:28px}
.gal>a img{width:100%;height:232px;object-fit:cover;display:block;margin-bottom:5px}
#info .gal button{position:absolute;top:98px;width:36px;height:36px;border:0;border-radius:50%;background:#ffffffe6;color:#0b1f3a;font-size:22px;line-height:1}
.th{display:flex;gap:6px;overflow-x:auto;padding:8px}.th:empty{display:none}.th img{height:42px;width:64px;object-fit:cover;border-radius:6px;cursor:pointer;opacity:.75}.th img:hover{opacity:1}
.rt,.g,details{margin:12px;background:#fff;border:1px solid #e1e6ee;border-radius:12px}
.rt{display:grid;grid-template-columns:1fr 1fr;gap:6px;padding:16px;color:#5b6b82}.rt>div+div{text-align:right}
.rt b{display:block;font-size:34px;font-weight:700;color:#0d1b2e;line-height:1.1}
.rt progress{grid-column:1/-1;width:100%;height:6px;appearance:none;border:0;margin:8px 0 2px}
.rt progress::-webkit-progress-bar{background:#e1e6ee;border-radius:3px}.rt progress::-webkit-progress-value{background:#f5a623;border-radius:3px}.rt progress::-moz-progress-bar{background:#f5a623}
.rt small{text-align:left!important}
.g{display:grid;grid-template-columns:1fr 1fr;padding:4px 0;font-variant-numeric:tabular-nums}.g:empty{display:none}
.g div{padding:9px 16px;color:#5b6b82;font-size:12px;border-left:4px solid transparent;overflow-wrap:anywhere}.g b{display:block;color:#0d1b2e;font-size:16px;font-weight:600}
details{padding:12px 16px}summary{cursor:pointer;font-weight:600}
#raw td,#raw th{background:none;font-size:11px;border-color:#e1e6ee;overflow-wrap:anywhere}#raw th{color:#5b6b82;font-weight:500}
@media(max-width:800px){#info{left:6px;right:6px;top:6px;width:auto;bottom:6px}}
#legend{position:absolute;z-index:999;bottom:22px;left:10px;right:10px;max-width:600px;padding:2px 6px;display:flex;justify-content:space-between;color:#000;font-weight:bold;border:1px solid #000}
@media(max-width:800px){body{flex-direction:column}#side{width:100%;height:45%}}
#side[hidden]{display:none}
#tog{position:absolute;z-index:999;top:12px;right:62px;padding:10px 14px;border:0;border-radius:8px;background:#0b1f3a;color:#fff;font-weight:700;box-shadow:0 3px 12px #0005}
#info{width:340px;font-size:13px}.hd{padding:10px 14px}.hd h2{font-size:21px}.hd span{font-size:12px}
.gal>a img{height:170px;margin-bottom:2px}#info .gal button{top:68px}.gal p{padding:14px}.th{padding:5px}.th img{height:32px;width:50px}
.rt,.g{margin:8px}.rt{padding:10px 14px}.rt b{font-size:26px}
.tabs{display:flex;margin:8px 8px 0;gap:4px}#info .tabs button{flex:1;padding:8px;border:0;border-radius:8px;background:#e1e6ee;color:#0d1b2e;font-weight:600}
#info .tabs button[aria-pressed=true]{background:#0b1f3a;color:#fff}
#live{grid-template-columns:repeat(3,1fr)}.g div{padding:6px 8px;font-size:11px}.g b{font-size:14px}#ac{grid-template-columns:1fr}
[data-tab][hidden]{display:none}#raw{width:calc(100% - 16px);margin:8px;background:#fff;border-radius:8px}#raw td,#raw th{font-size:12px;padding:5px 8px}#raw td{font-weight:600}
@media(max-width:800px){#info{width:auto}}
#legend{bottom:8px;right:150px;max-width:620px;padding:3px 0;font-size:11px;border-radius:3px}.leaflet-bottom.leaflet-right{bottom:30px}#tog{right:70px}
.leaflet-layer.dim{filter:brightness(.8) saturate(.85) contrast(1.12)}
.leaflet-tile-pane .names{filter:contrast(1.6) brightness(.8)}
#find-place{position:absolute;z-index:999;top:12px;left:370px;width:300px}#place{width:100%;padding:10px 14px;border:0;border-radius:8px;font-size:14px;box-shadow:0 3px 12px #0005}
#hits{background:#fff;border-radius:8px;overflow:hidden;margin-top:4px;box-shadow:0 3px 12px #0005}#hits:empty{display:none}
#hits button{display:block;width:100%;text-align:left;border:0;border-radius:0;background:#fff;color:#0d1b2e;padding:8px 14px}#hits button:hover,#hits button:focus{background:#dfeef0}
@media(max-width:800px){#find-place{top:58px;left:10px;right:10px;width:auto}}
#tog{top:12px;right:12px}.leaflet-top.leaflet-right{top:52px}
#find-place{max-width:calc(100% - 550px)}
@media(min-width:801px) and (max-width:1150px){#find-place{left:12px;max-width:calc(100% - 200px)}}
@media(max-width:800px){#find-place{max-width:none;right:70px}}
</style></head><body>
<div id="map"><button id="tog" aria-expanded="true">Hide flight list</button><div id="info"></div><div id="find-place"><input id="place" type="search" placeholder="Go to a city or airport" aria-label="Go to a city or airport" autocomplete="off"><div id="hits"></div></div><div id="legend"></div></div>
<div id="side">
<div class="bar"><b>Skytracker</b><span id="st">Loading flights</span></div>
<div class="bar"><input id="q" placeholder="Filter: callsign, hex, type, country"><button id="find">Find worldwide</button><button id="all">All flights</button><button id="mil">Military</button><button id="emg">7700</button>
<input id="min" type="number" placeholder="Min ft" style="width:80px"><input id="max" type="number" placeholder="Max ft" style="width:80px"><button id="rain">Rain</button><button id="csv">CSV</button></div>
<div id="scroll"></div>
<div class="bar"><button id="prev">Previous</button><button id="next">Next</button><span id="pg"></span></div>
</div>
<script>
const $=i=>document.getElementById(i),esc=s=>String(s??'').replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';');
const STOPS=[[0,20],[2000,32],[4000,43],[6000,54],[8000,72],[9000,85],[11000,140],[40000,300],[51000,360]];
function color(a){if(a==='ground')return'#8a6d4b';if(a==null)return'#999';let i=STOPS.findIndex(s=>s[0]>=a);if(i<0)return'hsl(360,88%,45%)';if(!i)return'hsl(20,88%,45%)';const[x,h]=STOPS[i-1],[y,k]=STOPS[i];return`hsl(${h+(k-h)*(a-x)/(y-x)},88%,45%)`}
const BAR=[0,500,1000,2000,4000,6000,8000,10000,20000,30000,40000];
$('legend').style.background=`linear-gradient(90deg,${BAR.map((v,i)=>color(v)+' '+(i+.5)/BAR.length*100+'%').join()})`;
$('legend').innerHTML=BAR.map(v=>`<span style="flex:1;text-align:center">${v<1000?v:v/1000+'k'}${v===40000?'+':''}</span>`).join('');
const map=L.map('map',{preferCanvas:true,worldCopyJump:true,scrollWheelZoom:false,zoomControl:false,zoomSnap:.25,zoomDelta:.5}).setView([40,5],4);
const tiles_=(u,c)=>L.tileLayer(u,{className:c.includes('Esri')?'':'dim',attribution:c+' | OpenSky Network, adsb.lol (ODbL), adsb.fi, airplanes.live',maxZoom:19});
const esri=n=>tiles_(`https://server.arcgisonline.com/ArcGIS/rest/services/${n}/MapServer/tile/{z}/{y}/{x}`,'Esri');
const carto=n=>tiles_(`https://{s}.basemaps.cartocdn.com/${n}/{z}/{x}/{y}.png`,'© OpenStreetMap, © CARTO');
const clear=esri('World_Street_Map').addTo(map);
L.Util.setOptions(clear,{className:'dim'});clear.remove().addTo(map);
L.control.layers({Map:clear,Satellite:esri('World_Imagery')},null,{collapsed:true}).addTo(map);
L.control.scale({position:'bottomright',metric:true,imperial:true}).addTo(map);
const half=t=>t.split(' ').map(p=>p.split(',').map(Number));
const SHAPES={narrow:half('0,-11 1.5,-8 1.5,-3 11,3 11,5 1.5,2 1.2,7 5,10 5,11 0,10'),
quad:half('0,-11 2,-8 2,-4 4,-2 4,-4 5,-4 5,-1 8,1 8,-1 9,-1 9,2 13,5 13,7 2,3 1.5,7 6,10 6,11 0,10'),
wide:half('0,-11 2,-8 2,-3 5,-1 5,-3 7,-3 7,1 13,5 13,7 2,3 1.5,7 6,10 6,11 0,10'),
biz:half('0,-11 1,-7 1,0 10,4 10,5 1,3 1,4 3,4 3,8 1,8 1,9 5,11 0,10'),
turbo:half('0,-10 1.5,-7 1.5,-3 4,-3 4,-6 5,-6 5,-3 12,-2 12,1 1.5,1 1,7 5,9 5,10 0,10'),
light:half('0,-8 1.5,-6 1.5,-3 11,-3 11,0 1.5,0 .7,6 4,7 4,9 0,8'),
glider:half('0,-7 1,-4 1,-2 14,-1 14,0 1,1 .5,6 4,7 4,8 0,8'),
fighter:half('0,-12 1.5,-5 2,-1 8,5 8,7 2,6 2,8 5,10 2,10 0,9'),
heli:half('0,-7 3,-4 3,1 1,3 1,9 3,9 3,10 0,11'),
drone:half('0,-4 2,-2 7,-7 9,-5 4,0 9,5 7,7 2,2 0,4'),
balloon:half('0,-9 5,-7 7,-2 5,3 2,6 2,9 0,9'),
vehicle:half('0,-5 4,-5 4,5 0,5'),unknown:half('0,-10 1.5,-6 1.5,-2 10,3 10,5 1.5,2 1,7 4,9 0,9')};
const SIZE={quad:1.6,wide:1.35,narrow:1,turbo:.95,biz:.8,light:.7,glider:.85,fighter:.85,heli:.9,drone:.8,balloon:.9,vehicle:.6,unknown:.9};
const types={},cats={};
function model(a){const t=a.t||types[a.hex]||'',c=a.cat||cats[a.hex]||'';
  if(c==='B2'||t==='BALL')return'balloon';if(c==='B1'||t==='GLID')return'glider';if(c==='B6')return'drone';if(c[0]==='C'||t==='GRND')return'vehicle';
  for(const[m,r]of[['quad',/^(A38|B74|A34|A124|C17|C5M|IL7|IL96|K35|E3)/],['wide',/^(A30|A31|A33|A35|B76|B77|B78|MD11|DC10)/],
  ['biz',/^(C25|C5[0-9]{2}|C56X|C68|C700|C750|CL[36]|GL|G280|E50P|E55P|F2TH|F900|FA[5-8]|LJ|H25B|PC24|HDJT|SF50)/],
  ['heli',/^(H[0-9]|EC|R22|R44|R66|B06|B407|B429|AS[35]|A109|A139|A169|A189|S76|S92|UH)/],['fighter',/^(F1[4-8]|F22|F35|EUFI|RFAL|T38|HAWK|A10$)/],
  ['turbo',/^(AT[4-7]|DH8|SF34|C130|A400|E120|JS|B190|D228|PC12|C208|BE20|B350|TBM)/],
  ['light',/^(C1[2-9][0-9]|C20[0-7]|C210|P28|PA|SR2|DA[24]|BE[3-6]|M20|RV|DR4|AT3)/]])if(r.test(t))return m;
  if(c==='A7')return'heli';if(t)return'narrow';
  return{A1:'light',A2:'biz',A3:'narrow',A4:'narrow',A5:'wide',A6:'fighter',B4:'light'}[c]||'unknown'}
const Plane=L.CircleMarker.extend({_updatePath(){if(!this._renderer._drawing)return;const c=this._renderer._ctx,p=this._point,o=this.options,m=o.model,h=SHAPES[m],k=o.s*SIZE[m];
c.save();c.translate(p.x,p.y);c.rotate((o.track||0)*Math.PI/180);c.scale(k,k);c.beginPath();
h.concat(h.slice().reverse().map(([x,y])=>[-x,y])).forEach(([x,y],i)=>i?c.lineTo(x,y):c.moveTo(x,y));
c.closePath();c.fillStyle=o.fillColor;c.fill();c.lineWidth=.8/k;c.strokeStyle='#000';c.stroke();
if(m==='heli'){c.beginPath();c.moveTo(-9,-9);c.lineTo(9,7);c.moveTo(9,-9);c.lineTo(-9,7);c.lineWidth=1.5/k;c.stroke()}c.restore()}});
const layer=L.layerGroup().addTo(map),trail=L.layerGroup().addTo(map),trails={};
let mode='all',all=[],shown=[],sel=null,extra='',page=0,sort='flight',rain,marks={},world=[],found=[];
const near=new Map(),running={},extras={};
const ft=m=>m==null?null:Math.round(m*3.281);
const sky=s=>({at:s[3],hex:s[0],flight:(s[1]||'').trim(),country:s[2],lon:s[5],lat:s[6],alt_baro:s[8]?'ground':ft(s[7]),alt_geom:ft(s[13]),gs:s[9]==null?null:Math.round(s[9]*1.944),track:s[10],baro_rate:s[11]==null?null:Math.round(s[11]*196.85),squawk:s[14],cat:[,,'A1','A2','A3','A4','A5','A6','A7','B1','B2',,'B4',,'B6',,'C1','C2'][s[17]]});
async function api(u){const r=await fetch(u,{signal:AbortSignal.timeout(45000)}),j=await r.json();if(!r.ok)throw Error(j.error);j.age=+r.headers.get('X-Age');return j}
async function once(key,fn){if(running[key])return;running[key]=true;try{await fn()}catch(e){$('st').textContent='Update failed, retrying: '+e.message}running[key]=false}
const heads={},hist={};
function record(a){const t=trails[a.hex]??=[],l=t.at(-1);
  if(a.t)types[a.hex]=a.t;if(a.category||a.cat)cats[a.hex]=a.category||a.cat;
  if(!l||l[0]!==a.lat||l[1]!==a.lon){const v=hist[a.hex]??=[];v.push([Date.now()/1000,a.alt_baro==='ground'?0:a.alt_baro??0,a.gs??0]);if(v.length>300)v.shift()}
  let h=a.alt_baro==='ground'?a.true_heading??a.mag_heading??a.track??a.calc_track:a.track??a.true_heading??a.calc_track;
  if(h==null&&l&&map.distance(l,[a.lat,a.lon])>15){const r=Math.PI/180;h=Math.atan2((a.lon-l[1])*Math.cos(a.lat*r),a.lat-l[0])/r}
  if(h!=null)heads[a.hex]=h;if(!l||l[0]!==a.lat||l[1]!==a.lon)t.push([a.lat,a.lon,a.alt_baro]);if(t.length>300)t.shift()}
function merge(){
  if(mode==='all'){
    const m=new Map(world.map(a=>[a.hex,a]));
    for(const[h,n]of near){if(Date.now()-n.time>180000&&h!==sel)near.delete(h);else m.set(h,m.get(h)?.at>n.a.at?{...n.a,...m.get(h)}:{...m.get(h),...n.a})}
    all=[...m.values()];
  }else all=found;
  all.forEach(record);
}
const stamp=a=>(a.at=Date.now()/1000-(a.seen_pos||0),a);
const keep=list=>{for(const a of list)if(a.lat!=null){stamp(a);near.set(a.hex,{a,time:Date.now()});const i=found.findIndex(x=>x.hex===a.hex);if(i>=0)found[i]=a}};
function show(note){merge();$('st').textContent=`${all.length} aircraft, ${note}`;if(!frame)draw(true)}
let worldBad=false,cell=0;
const sweep=()=>once('sweep',async()=>{
  if(mode!=='all'||!worldBad||map.getZoom()>=6)return;
  const b=map.getBounds(),c=map.getCenter(),cells=[];
  for(let y=Math.max(b.getSouth(),-55)+3;y<Math.min(b.getNorth(),70)+3;y+=6){const dx=6/Math.cos(y*Math.PI/180);
    for(let x=b.getWest()+dx/2;x<b.getEast()+dx/2;x+=dx)cells.push(L.latLng(y,x))}
  cells.sort((p,q)=>c.distanceTo(p)-c.distanceTo(q));cells.length=Math.min(cells.length,50);if(!cells.length)return;
  const p=cells[cell++%cells.length].wrap(),j=await api(`/v2/point/${p.lat.toFixed(2)}/${p.lng.toFixed(2)}/250`);
  keep(j.ac||j.aircraft||[]);if(mode==='all')show('filling the map area by area (worldwide feed unavailable)')});
const loadWorld=()=>once('world',async()=>{if(mode!=='all')return;let j;try{j=await api('/world')}catch(e){worldBad=true;throw e}worldBad=j.age>600;world=(j.states||[]).map(sky).filter(a=>a.lat!=null);if(mode==='all')show(`worldwide data ${j.age}s old`)});
const loadNear=()=>once('near',async()=>{
  if(mode!=='all'||map.getZoom()<5)return;
  const c=map.getCenter().wrap(),r=Math.min(250,Math.ceil(map.getCenter().distanceTo(map.getBounds().getNorthEast())/1852));
  const j=await api(`/v2/point/${c.lat.toFixed(2)}/${c.lng.toFixed(2)}/${r}`);keep(j.ac||j.aircraft||[]);if(mode==='all')show('live in this view')});
const loadFound=()=>once('found',async()=>{const m=mode;if(m==='all')return;const j=await api(m);if(m!==mode)return;found=(j.ac||j.aircraft||[]).filter(a=>a.lat!=null).map(stamp);show('search results')});
const loadSel=()=>once('sel',async()=>{
  const h=sel;if(!h)return;const j=await api('/v2/hex/'+h);keep(j.ac||j.aircraft||[]);
  const i=all.findIndex(x=>x.hex===h),n=near.get(h);if(h!==sel||!n||i<0)return;
  const a=all[i];if(!(a.at>n.a.at))Object.assign(a,n.a);record(a);if(marks[h])place(a);info()});
function draw(quiet){
  const q=$('q').value.trim().toLowerCase(),lo=+$('min').value||-1e9,hi=+$('max').value||1e9;
  shown=all.filter(a=>{const h=a.alt_baro==='ground'?0:a.alt_baro??0;return h>=lo&&h<=hi&&(!q||[a.hex,a.flight,a.r,a.t,a.country,a.squawk].join(' ').toLowerCase().includes(q))});
  const keepSet=new Set();
  for(const a of shown){keepSet.add(a.hex);place(a)}
  for(const h in marks)if(!keepSet.has(h)){layer.removeLayer(marks[h]);delete marks[h]}
  if(quiet!==true||Date.now()-tabled>6000){table();tabled=Date.now()}
  info();
}
let tabled=0;
function predict(a){
  const h=a.track??heads[a.hex],dt=Math.min(Math.max(Date.now()/1000-(a.at||0),0),120);
  if(!a.at||a.alt_baro==='ground'||!(a.gs>40)||h==null)return[a.lat,a.lon];
  const d=a.gs*.514444*dt/111320,r=Math.PI/180;
  return[a.lat+d*Math.cos(h*r),a.lon+d*Math.sin(h*r)/Math.cos(a.lat*r)];
}
function place(a){
  const h=a.hex,kind=model(a),k=h===sel?1.6:map.getZoom()<6?.6:1,radius=15*k*SIZE[kind];
  const o={track:heads[h],model:kind,s:k,radius,fillColor:color(a.alt_baro)};
  let m=marks[h];
  if(!m){marks[h]=new Plane(predict(a),o).on('click',()=>pick(h)).addTo(layer);return}
  Object.assign(m.options,o);m._radius=radius;m.setLatLng(predict(a));
}
function table(){
  const val=a=>sort==='alt_baro'?(a.alt_baro==='ground'?0:a.alt_baro??-1):sort==='gs'?a.gs??-1:String(a[sort]||'~');
  shown.sort((a,b)=>typeof val(a)==='number'?val(b)-val(a):val(a).localeCompare(val(b)));
  const n=Math.max(1,Math.ceil(shown.length/200));page=Math.max(0,Math.min(page,n-1));
  $('pg').textContent=`Page ${page+1} of ${n}`;
  $('scroll').innerHTML='<table><tr><th data-s="flight">Callsign</th><th data-s="hex">Hex</th><th data-s="t">Type</th><th data-s="country">Country</th><th data-s="alt_baro">Alt ft</th><th data-s="gs">Kt</th></tr>'+shown.slice(page*200,page*200+200).map(a=>`<tr data-h="${esc(a.hex)}"><td>${esc(a.flight||a.r)}</td><td>${esc(a.hex)}</td><td>${esc(a.t)}</td><td>${esc(a.country)}</td><td style="background:${color(a.alt_baro)}">${esc(a.alt_baro)}</td><td>${esc(Math.round(a.gs??0))}</td></tr>`).join('')+'</table>';
}
let pics=[],pic=0,route=null,tab=0,ac={},flown=null;
const NAMES={hex:'ICAO 24-bit address',flight:'Callsign',r:'Registration',t:'Aircraft type',desc:'Description',country:'Country',lat:'Latitude',lon:'Longitude',alt_baro:'Barometric altitude (ft)',alt_geom:'GPS altitude (ft)',gs:'Ground speed (kt)',ias:'Indicated airspeed (kt)',tas:'True airspeed (kt)',mach:'Mach',track:'Track (°)',true_heading:'True heading (°)',mag_heading:'Magnetic heading (°)',roll:'Roll (°)',baro_rate:'Vertical rate (ft/min)',geom_rate:'GPS vertical rate (ft/min)',squawk:'Squawk',emergency:'Emergency',category:'Category',nav_qnh:'Altimeter setting (hPa)',nav_altitude_mcp:'Selected altitude (ft)',nav_heading:'Selected heading (°)',wd:'Wind direction (°)',ws:'Wind speed (kt)',oat:'Outside air temp (°C)',tat:'Total air temp (°C)',messages:'Messages received',seen:'Last message (s ago)',seen_pos:'Last position (s ago)',rssi:'Signal (dBFS)'};
function showTab(){document.querySelectorAll('[data-tab]').forEach(e=>e.hidden=+e.dataset.tab!==tab);document.querySelectorAll('[data-t]').forEach(e=>e.setAttribute('aria-pressed',+e.dataset.t===tab))}
$('tog').onclick=()=>{const h=$('side').hidden=!$('side').hidden;$('tog').textContent=h?'Show flight list':'Hide flight list';$('tog').setAttribute('aria-expanded',!h);map.invalidateSize()};
L.DomEvent.disableClickPropagation($('tog'));
const na=(v,u='')=>v==null||v===''?'N/A':typeof v==='number'?`${Math.round(v).toLocaleString()} ${u}`:v;
const tiles=list=>list.map(([k,v,c])=>`<div ${c?`style="border-left-color:${c}"`:''}>${k}<b>${esc(v)}</b></div>`).join('');
const clock=(t,z)=>t?new Date(t*1000).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit',timeZone:z}):'N/A';
function spark(title,pts){if(pts.length<2)return`<small>${title}: collecting data</small>`;const x0=pts[0][0],w=pts.at(-1)[0]-x0||1,top=Math.max(...pts.map(p=>p[1]))||1;
  return`<small>${title}, peak ${Math.round(top).toLocaleString()}</small><svg viewBox="0 0 300 50" preserveAspectRatio="none" width="100%" height="50"><polyline fill="none" stroke="#f5a623" stroke-width="2" points="${pts.map(p=>`${(p[0]-x0)/w*300},${48-p[1]/top*46}`).join(' ')}"/></svg>`}
function drawTrail(){
  trail.clearLayers();
  const pts=[...(flown||[]).filter(p=>p[1]!=null).map(p=>[p[1],p[2],p[5]?'ground':p[3]==null?null:p[3]*3.281]),...(trails[sel]||[])];
  for(let i=1;i<pts.length;i++){const a=pts[i-1],b=pts[i];if(Math.abs(a[1]-b[1])<180)L.polyline([[a[0],a[1]],[b[0],b[1]]],{color:color(b[2]),weight:2.5,interactive:false}).addTo(trail)}
}
function info(){
  drawTrail();const a=all.find(x=>x.hex===sel);if(!a||!$('live'))return;
  $('live').innerHTML=tiles([['Barometric altitude',a.alt_baro==='ground'?'0 ft (ground)':na(a.alt_baro,'ft'),color(a.alt_baro)],['Vertical speed',na(a.baro_rate??a.geom_rate,'ft/min')],['GPS altitude',na(a.alt_geom,'ft')],
  ['Ground speed',na(a.gs,'kt')],['True airspeed',na(a.tas,'kt')],['Indicated airspeed',na(a.ias,'kt')],['Mach',a.mach??'N/A'],['Track',na(heads[a.hex],'°')],['Wind',a.ws==null?'N/A':`${a.wd}°, ${a.ws} kt`],['Temperature',na(a.oat,'°C')],['Squawk',na(a.squawk)],['ICAO 24-bit address',a.hex],['Latitude',a.lat.toFixed(5)],['Longitude',a.lon.toFixed(5)],['Data source',a.type?a.type.replace(/_/g,' '):'OpenSky Network']]);
  const past=(flown||[]).map(p=>[p[0],(p[3]||0)*3.281]),now=hist[a.hex]||[];
  $('graph').innerHTML=spark('Altitude (ft)',[...past,...now.filter(p=>!past.length||p[0]>past.at(-1)[0])])+spark('Ground speed (kt)',now.map(p=>[p[0],p[2]]));
  $('ac').innerHTML=tiles([['Aircraft type',na(ac.model||a.desc)],['Type code',na(a.t||ac.code)],['Registration',na(a.r||ac.reg)],['Country of registration',na(ac.country||a.country)],['Serial number (MSN)',na(ac.msn)],['Age',a.year?`${new Date().getFullYear()-a.year} years (built ${a.year})`:'N/A'],['Category',na(model(a))+(a.category?` (${a.category})`:'')],['Owner / operator',na(ac.owner||a.ownOp)]]);
  const reg=a.r||ac.reg;$('links').innerHTML=reg?`<a href="https://www.flightradar24.com/data/aircraft/${encodeURIComponent(reg.toLowerCase())}" target="_blank" rel="noopener">Recent ${esc(reg)} flights on FlightRadar24</a><br><a href="https://www.jetphotos.com/registration/${encodeURIComponent(reg)}" target="_blank" rel="noopener">More photos on JetPhotos</a>`:'';
  $('raw').innerHTML=Object.entries(a).map(([k,v])=>`<tr><th>${esc(NAMES[k]||k)}</th><td>${esc(typeof v==='object'?JSON.stringify(v):v)}</td></tr>`).join('');
  drawRoute(a);
}
let ports=[],legs=[],plan=null,noKey=false;const zones={};
const km=(p,lat,lon)=>map.distance([p.latitude,p.longitude],[lat,lon])/1000;
const turn=(p,a)=>{const r=Math.PI/180,x=Math.sin((p.longitude-a.lon)*r)*Math.cos(p.latitude*r),y=Math.cos(a.lat*r)*Math.sin(p.latitude*r)-Math.sin(a.lat*r)*Math.cos(p.latitude*r)*Math.cos((p.longitude-a.lon)*r);return Math.abs((Math.atan2(x,y)/r-heads[a.hex]+540)%360-180)};
function nearest(lat,lon,max,ok=()=>true){let best=null,score=1e9;for(const p of ports){if(Math.abs(p.latitude-lat)>1.5)continue;const d=km(p,lat,lon),v=p.big?d*.5:d;if(d<max&&v<score&&ok(p)){best=p;score=v}}return best}
function resolve(a){
  const ground=a.alt_baro==='ground',first=flown?.[0];
  const dep=first&&(first[5]||first[3]<1500)?nearest(first[1],first[2],10):null;
  const here=ground?nearest(a.lat,a.lon,7):null;
  const arr=!ground&&a.alt_baro<9000&&(a.baro_rate??0)<-300&&heads[a.hex]!=null?nearest(a.lat,a.lon,70,p=>turn(p,a)<30):null;
  if(plan){const by=c=>ports.find(p=>p.code===c),o=by(plan.dep_iata),d=by(plan.arr_iata);
    if(o&&d&&km(o,a.lat,a.lon)+km(d,a.lat,a.lon)<=km(o,d.latitude,d.longitude)*1.35+200&&(!dep||km(o,dep.latitude,dep.longitude)<30))return{o,d,ot:'Flight plan',dt:'Flight plan'}}
  const fits=([o,d])=>{const od=km(o,d.latitude,d.longitude),x=km(o,a.lat,a.lon),y=km(d,a.lat,a.lon);
    if(x+y>od*1.2+120)return false;
    if(dep&&km(o,dep.latitude,dep.longitude)>30)return false;
    if(arr&&km(d,arr.latitude,arr.longitude)>60)return false;
    if(here&&Math.min(x,y)>15)return false;
    return ground||x<150||y<150||heads[a.hex]==null||turn(d,a)<100};
  const leg=legs.find(fits);
  if(leg)return{o:leg[0],d:leg[1],ot:dep?'Confirmed by track':'Listed route',dt:arr?'Matches approach':'Listed route'};
  return{o:dep||(here&&!flown?here:null),d:arr,ot:'Observed',dt:'Likely, from approach'};
}
function drawRoute(a){
  if(!$('rt'))return;const{o,d,ot,dt}=resolve(a),dep=o&&flown?.[0]&&km(o,flown[0][1],flown[0][2])<20?(flown.find(p=>!p[5])||flown[0])[0]:null;
  const x=o?km(o,a.lat,a.lon):null,y=d?km(d,a.lat,a.lon):null,eta=y!=null&&a.gs>100&&a.alt_baro!=='ground'?Date.now()/1000+y/(a.gs*1.852)*3600:null;
  const end=(p,how,label,t)=>{if(!p)return'<div><b>?</b>Unknown</div>';
    if(!(p.code in zones)){zones[p.code]=null;fetch(`https://api.open-meteo.com/v1/forecast?latitude=${p.latitude}&longitude=${p.longitude}&timezone=auto`).then(r=>r.json()).then(z=>{zones[p.code]=z;info()}).catch(()=>{})}
    const z=zones[p.code];return`<div><b>${esc(p.code)}</b>${esc(p.city)}<br><small>${z?.timezone?esc(z.timezone_abbreviation):''}<br>${label}: <strong>${clock(t,z?.timezone)}</strong><br>${how}${how==='Flight plan'&&plan?`<br>Scheduled: ${esc((label.startsWith('Actual')?plan.dep_time:plan.arr_time)?.slice(-5)||'N/A')}`:''}</small></div>`};
  $('rt').innerHTML=`<div class="rt">${end(o,ot,'Actual departure',dep)}${end(d,dt,'Estimated arrival',eta)}${x!=null&&y!=null?`<progress value="${x/(x+y)}"></progress>`:''}<small style="grid-column:1/-1">${x==null?'':Math.round(x)+' km flown. '}${y==null?'':Math.round(y)+' km to go (straight line).'}</small>${noKey&&ot!=='Flight plan'?'<small style="grid-column:1/-1">For today’s flight plan, add your free AirLabs key to airlabs_key.txt and restart.</small>':''}</div>`;
}
function gallery(){
  const g=$('gal');if(!g)return;const p=pics[pic];
  g.innerHTML=p?`<a href="${esc(p.link)}" target="_blank" rel="noopener"><img src="${esc(p.src)}" alt="Aircraft photo"></a>${pics.length>1?'<button data-p="-1" style="left:6px">‹</button><button data-p="1" style="right:6px">›</button>':''}<div>Photo ${pic+1} of ${pics.length}, © ${esc(p.by)}</div><div class="th">${pics.map((q,i)=>`<img data-i="${i}" src="${esc(q.thumb)}">`).join('')}</div>`:'<p>No photos found yet</p>';
}
function size(h,s){const m=marks[h];if(m){m.options.s=s;m.options.radius=m._radius=15*s*SIZE[m.options.model];m.redraw()}}
async function pick(h){
  size(sel,map.getZoom()<6?.6:1);sel=h;size(h,1.6);pics=[];pic=0;route=null;ac={};flown=null;
  const a=all.find(x=>x.hex===h);if(!a)return;const cs=(a.flight||'').trim();
  $('info').innerHTML=`<div class="hd"><div><h2 id="title">${esc(cs||a.r||h)}</h2><span id="al">${esc([a.t,a.r].filter(Boolean).join(', '))}</span></div><button data-x aria-label="Close">×</button></div><div class="gal" id="gal"></div><div class="tabs">${['Flight','Aircraft','All data'].map((n,i)=>`<button data-t="${i}">${n}</button>`).join('')}</div><div data-tab="0"><div id="rt"></div><div class="g" id="live"></div><div class="rt" style="display:block" id="graph"></div></div><div data-tab="1"><div class="g" id="ac"></div><div id="links" style="padding:4px 16px 12px"></div></div><div data-tab="2"><table id="raw"></table></div>`;
  showTab();gallery();info();map.panTo([a.lat,a.lon]);loadSel();
  const get=u=>extras[u]??=fetch(u).then(r=>r.ok?r.json():null).catch(()=>null);
  const on=(u,fn)=>get(u).then(j=>{if(sel===h&&j){fn(j);info()}});
  const add=list=>{pics.push(...list);gallery()};
  on('https://api.planespotters.net/pub/photos/hex/'+h,j=>add((j.photos||[]).map(p=>({src:p.thumbnail_large.src,thumb:p.thumbnail.src,link:p.link,by:p.photographer+', Planespotters.net'}))));
  on('/photos/'+h,j=>add((j.data||[]).map(p=>({src:p.image,thumb:p.image,link:p.link,by:p.photographer+', airport-data.com'}))));
  on('https://api.adsbdb.com/v0/aircraft/'+h,j=>{const i=j.response?.aircraft;if(i)Object.assign(ac,{model:`${i.manufacturer} ${i.type}`,code:i.icao_type,reg:i.registration,country:i.registered_owner_country_name,owner:i.registered_owner})});
  on('/acinfo/'+h,j=>{ac.msn=j.cn});
  on('/track/'+h,j=>{flown=j.path});
  legs=[];plan=null;
  if(/^[A-Z0-9]{3,8}$/.test(cs))on('/plan/'+cs,j=>{plan=j.response||null;noKey=!!j.nokey});
  if(!ports.length)on('/airports',j=>{ports=toPorts(j)});
  if(/^[A-Z0-9]{3,8}$/.test(cs))on('/route/'+cs,j=>{
    const v=(j.vrs?._airports||[]).map(p=>({code:p.iata||p.icao,city:p.location||p.name,latitude:p.lat,longitude:p.lon}));
    legs=v.slice(1).map((d,i)=>[v[i],d]);
    const f=j.db?.response?.flightroute,n=p=>({code:p.iata_code||p.icao_code,city:p.municipality,latitude:p.latitude,longitude:p.longitude});
    if(f){legs.push([n(f.origin),n(f.destination)]);
      $('title').textContent=[cs,f.callsign_iata].filter((v,i,l)=>v&&l.indexOf(v)===i).join(' / ');
      $('al').textContent=[f.airline?.name,a.t,a.r].filter(Boolean).join(', ')}
  });
}
$('scroll').onclick=e=>{const s=e.target.dataset.s,r=e.target.closest('[data-h]');if(s){sort=s;table()}else if(r)pick(r.dataset.h)};
$('info').onclick=e=>{const d=e.target.dataset;if('x'in d){sel=null;$('info').innerHTML='';draw()}if(d.p){pic=(pic+ +d.p+pics.length)%pics.length;gallery()}if(d.i){pic=+d.i;gallery()}if(d.t){tab=+d.t;showTab()}};
$('q').oninput=()=>{page=0;draw()};$('min').onchange=$('max').onchange=()=>draw();
$('prev').onclick=()=>{page--;table()};$('next').onclick=()=>{page++;table()};
const go=m=>{mode=m;page=0;found=[];if(m==='all'){show('worldwide');loadWorld();loadNear()}else loadFound()};
$('all').onclick=()=>{$('q').value='';go('all')};$('mil').onclick=()=>go('/v2/mil');$('emg').onclick=()=>go('/v2/squawk/7700');
$('find').onclick=()=>{const v=$('q').value.trim().toUpperCase();if(!v)return;$('q').value='';go((/^[0-9A-F]{6}$/.test(v)?'/v2/hex/':'/v2/callsign/')+encodeURIComponent(v))};
$('rain').onclick=async()=>{if(rain){rain.remove();rain=null;return}const j=await api('https://api.rainviewer.com/public/weather-maps.json');rain=L.tileLayer(j.host+j.radar.past.at(-1).path+'/256/{z}/{x}/{y}/2/1_1.png',{opacity:.6,maxNativeZoom:7}).addTo(map)};
$('csv').onclick=()=>{const k=['hex','flight','r','t','country','lat','lon','alt_baro','gs','track','squawk'],a=document.createElement('a');a.href=URL.createObjectURL(new Blob([[k,...shown.map(x=>k.map(f=>x[f]??''))].map(r=>r.join(',')).join('\n')]));a.download='flights.csv';a.click()};
let wait;map.on('moveend',()=>{clearTimeout(wait);wait=setTimeout(loadNear,400)});
let target,anchor,frame=0;
function step(){
  const z=map.getZoom(),next=Math.abs(target-z)<.01?target:z+(target-z)*.25;
  const at=map.containerPointToLatLng(anchor),off=anchor.subtract(map.getSize().divideBy(2));
  map._move(map.unproject(map.project(at,next).subtract(off),next),next);
  if(next!==target)frame=requestAnimationFrame(step);else{frame=0;map._moveEnd(true)}
}
map.getContainer().addEventListener('wheel',e=>{
  e.preventDefault();
  if(!frame){map._stop();target=map.getZoom();map._moveStart(true,false)}
  target=Math.max(3,Math.min(18,target-e.deltaY*(e.deltaMode?30:1)/(e.ctrlKey?40:180)));
  anchor=map.mouseEventToContainerPoint(e);
  if(!frame)frame=requestAnimationFrame(step);
},{passive:false});
L.DomEvent.disableScrollPropagation($('info'));
const toPorts=j=>j.map(([code,city,latitude,longitude,big,name,icao])=>({code,city,latitude,longitude,big,name,icao}));
let found_=[],typing,asked=0;
async function lookup(){
  const q=$('place').value.trim(),n=++asked;if(q.length<2){$('hits').innerHTML='';return}
  if(!ports.length)try{ports=toPorts(await api('/airports'))}catch{}
  const t=q.toLowerCase(),rank=p=>(p.code.toLowerCase()===t||p.icao.toLowerCase()===t?0:p.big?1:2);
  const air=ports.filter(p=>rank(p)===0||(t.length>2&&(p.city+' '+p.name).toLowerCase().includes(t))).sort((a,b)=>rank(a)-rank(b)).slice(0,5).map(p=>({label:`✈ ${p.name} (${p.code})`,at:[p.latitude,p.longitude],z:12}));
  const geo=await fetch('https://geocoding-api.open-meteo.com/v1/search?count=5&name='+encodeURIComponent(q)).then(r=>r.json()).catch(()=>({}));
  if(n!==asked)return;
  const city=(geo.results||[]).map(c=>({label:[c.name,c.admin1,c.country].filter(Boolean).join(', '),at:[c.latitude,c.longitude],z:10}));
  found_=/^[a-z]{3,4}$/i.test(q)&&air.length&&rank(ports.find(p=>air[0].label.endsWith(`(${p.code})`)))===0?[...air,...city]:[...city,...air];
  $('hits').innerHTML=found_.length?found_.map((h,i)=>`<button data-n="${i}">${esc(h.label)}</button>`).join(''):'<button disabled>No city or airport found</button>';
}
function goTo(h){if(!h)return;map.setView(h.at,h.z);$('place').value=h.label;$('hits').innerHTML=''}
$('place').oninput=()=>{clearTimeout(typing);typing=setTimeout(lookup,300)};
$('place').onkeydown=async e=>{if(e.key==='Enter'){clearTimeout(typing);await lookup();goTo(found_[0])}if(e.key==='Escape')$('hits').innerHTML=''};
$('hits').onclick=e=>goTo(found_[e.target.dataset.n]);
L.DomEvent.disableClickPropagation($('find-place'));L.DomEvent.disableScrollPropagation($('find-place'));
const every=(ms,fn)=>setInterval(()=>{if(!document.hidden)fn()},ms);
every(1000,loadSel);every(2000,loadNear);every(5000,loadFound);
let ticks=0;every(1000,()=>{if(frame||(++ticks%4&&map.getZoom()<7))return;const b=map.getBounds().pad(.1);for(const a of shown){const m=marks[a.hex];if(m&&b.contains(m.getLatLng()))m.setLatLng(predict(a))}});every(30000,loadWorld);every(2500,sweep);
loadWorld();loadNear();
</script></body></html>'''

if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0" if HOSTED else "127.0.0.1", PORT), App)
    url = f"http://127.0.0.1:{PORT}"
    print("Skytracker running at", url, "(Ctrl+C to stop)")
    if not HOSTED:
        threading.Timer(1, webbrowser.open, [url]).start()
    server.serve_forever()
