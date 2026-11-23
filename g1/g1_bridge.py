#!/usr/bin/env python3
"""
g1_bridge.py - control your phone from Even G1 glasses.

Run in Termux:   python3 g1_bridge.py
Then open in Chrome (Android):   http://localhost:8765
Needs:  pkg install python termux-api   (+ the Termux:API app from F-Droid)

Flow: glasses tap -> Chrome (Web Bluetooth) -> this server -> Termux command
      -> result text -> Chrome -> glasses display
"""
import json
import datetime
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8765
state = {"torch": False}


def sh(cmd, timeout=8):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return (r.stdout or r.stderr).strip()
    except Exception as e:
        return "error: %s" % e


# ---------- actions (edit / add your own here) ----------
def a_battery():
    try:
        j = json.loads(sh(["termux-battery-status"]))
        return "Battery %s%% %s" % (j["percentage"], str(j["status"]).lower())
    except Exception:
        return "Battery: need termux-api"


def a_time():
    return datetime.datetime.now().strftime("%a %b %d  %I:%M %p")


def a_torch():
    state["torch"] = not state["torch"]
    sh(["termux-torch", "on" if state["torch"] else "off"])
    return "Flashlight " + ("ON" if state["torch"] else "OFF")


def _vol(delta):
    try:
        j = json.loads(sh(["termux-volume"]))
        m = [x for x in j if x["stream"] == "music"][0]
        new = max(0, min(m["max_volume"], m["volume"] + delta))
        sh(["termux-volume", "music", str(new)])
        return "Volume %d/%d" % (new, m["max_volume"])
    except Exception:
        return "Volume: need termux-api"


def a_vol_up():
    return _vol(1)


def a_vol_down():
    return _vol(-1)


def a_vibrate():
    sh(["termux-vibrate", "-d", "300"])
    return "Buzz!"


def a_google():
    sh(["termux-open-url", "https://www.google.com"])
    return "Opened Google"


MENU = [
    ("Battery", a_battery),
    ("Time", a_time),
    ("Flashlight", a_torch),
    ("Volume +", a_vol_up),
    ("Volume -", a_vol_down),
    ("Vibrate phone", a_vibrate),
    ("Open Google", a_google),
]

# ---------- web page ----------
PAGE = r'''<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>G1 Bridge</title>
<style>
body{background:#000;color:#0f0;font:15px monospace;margin:0;padding:12px}
button{background:#031;color:#0f0;border:1px solid #0f0;padding:10px;margin:3px;font:inherit}
.sel{background:#0f0;color:#000}
#menu div{padding:8px;border:1px solid #060;margin:3px 0}
#log{white-space:pre-wrap;color:#6a6;height:180px;overflow:auto;border-top:1px solid #060;margin-top:8px;padding-top:6px}
</style></head><body>
<h3>G1 BRIDGE</h3>
<button id="cL">Connect LEFT</button><button id="cR">Connect RIGHT</button>
<button id="tst">Send test</button>
<p>Left tap = up, Right tap = down, Double tap = run</p>
<div id="menu"></div><div id="log"></div>
<script>
const NUS="6e400001-b5a3-f393-e0a9-e50e24dcca9e";
const WRITE="6e400002-b5a3-f393-e0a9-e50e24dcca9e";
const NOTIFY="6e400003-b5a3-f393-e0a9-e50e24dcca9e";
const sides={L:null,R:null};
let items=[],sel=0,seq=0,last=0;
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const logEl=document.getElementById("log");
function log(t){logEl.textContent=t+"\n"+logEl.textContent;}
function drawMenu(){
  const m=document.getElementById("menu");m.innerHTML="";
  items.forEach((n,i)=>{const d=document.createElement("div");
    d.textContent=n;if(i===sel)d.className="sel";
    d.onclick=()=>{sel=i;drawMenu();run();};m.appendChild(d);});
}
async function sendText(txt){
  const enc=new TextEncoder().encode(txt).slice(0,180);
  const p=new Uint8Array(9+enc.length);
  p.set([0x4E,(seq++)&255,1,0,0x31,0,0,1,1]);
  p.set(enc,9);
  for(const s of ["L","R"]){
    if(!sides[s])continue;
    try{await sides[s].w.writeValueWithoutResponse(p);}catch(e){log("send "+s+" failed: "+e);}
    await sleep(150);
  }
}
function menuText(){
  const start=Math.max(0,Math.min(sel-1,items.length-4));
  return items.slice(start,start+4).map((n,i)=>(start+i===sel?"> ":"  ")+n).join("\n");
}
async function showMenu(){drawMenu();await sendText(menuText());}
async function run(){
  const r=await fetch("/run",{method:"POST",body:JSON.stringify({i:sel})});
  const j=await r.json();log("RUN "+items[sel]+" -> "+j.text);
  await sendText(j.text);await sleep(3000);await showMenu();
}
function onEvt(side,d){
  const hex=Array.from(d).map(b=>b.toString(16).padStart(2,"0")).join(" ");
  log(side+": "+hex);
  if(d[0]!==0xF5)return;
  const now=Date.now();if(now-last<500)return;
  if(d[1]===1){last=now;
    sel=side==="L"?(sel+items.length-1)%items.length:(sel+1)%items.length;showMenu();}
  else if(d[1]===0){last=now;run();}
}
async function connect(side){
  try{
    const dev=await navigator.bluetooth.requestDevice({filters:[{namePrefix:"Even G1"}],optionalServices:[NUS]});
    if(!dev.name.includes("_"+side+"_"))log("WARNING: "+dev.name+" may be the wrong side");
    const srv=await dev.gatt.connect();const svc=await srv.getPrimaryService(NUS);
    const w=await svc.getCharacteristic(WRITE);const n=await svc.getCharacteristic(NOTIFY);
    await n.startNotifications();
    n.addEventListener("characteristicvaluechanged",e=>onEvt(side,new Uint8Array(e.target.value.buffer)));
    sides[side]={dev,w};log("Connected "+side+": "+dev.name);
    try{await navigator.wakeLock.request("screen");}catch(e){}
    if(sides.L&&sides.R)showMenu();
  }catch(e){log("connect "+side+" failed: "+e);}
}
document.getElementById("cL").onclick=()=>connect("L");
document.getElementById("cR").onclick=()=>connect("R");
document.getElementById("tst").onclick=()=>sendText("G1 bridge OK");
fetch("/menu").then(r=>r.json()).then(j=>{items=j;drawMenu();});
</script></body></html>'''


class H(BaseHTTPRequestHandler):
    def _ok(self):
        # only accept requests that come from this page itself
        o = self.headers.get("Origin")
        return o is None or o in ("http://localhost:%d" % PORT, "http://127.0.0.1:%d" % PORT)

    def _send(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if not self._ok():
            return self._send(403, "{}")
        if self.path == "/":
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if self.path == "/menu":
            return self._send(200, json.dumps([n for n, _ in MENU]))
        self._send(404, "{}")

    def do_POST(self):
        if not self._ok() or self.path != "/run":
            return self._send(403, "{}")
        try:
            n = int(self.headers.get("Content-Length", 0))
            i = int(json.loads(self.rfile.read(n))["i"])
            text = MENU[i][1]()
        except Exception as e:
            text = "error: %s" % e
        self._send(200, json.dumps({"text": text}))

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print("G1 bridge running. Open Chrome at http://localhost:%d" % PORT)
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
