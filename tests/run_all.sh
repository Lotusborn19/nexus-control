#!/usr/bin/env bash
# NEXUS CONTROL bug check: every layer, start to finish.   bash tests/run_all.sh
cd "$(dirname "$0")/.." || exit 1
ROOT="$PWD"; P=0; F=0
ok(){ echo "PASS  $1"; P=$((P+1)); }
bad(){ echo "FAIL  $1"; F=$((F+1)); }
t(){ local name="$1"; shift; if "$@" >/tmp/nc-check.log 2>&1; then ok "$name"; else bad "$name"; tail -15 /tmp/nc-check.log; fi; }

echo "== 1. Python compiles"
for f in $(git ls-files '*.py' 2>/dev/null || find . -name '*.py' -not -path './.git/*'); do t "compile $f" python3 -m py_compile "$f"; done
echo "== 2. GHOST selftest";      t "ghost selftest (23)" python3 ghost/ghost.py selftest
echo "== 3. life selftest";       t "life selftest (29)" python3 ghost/life.py selftest
echo "== 4. NYX + Commerce";      t "agents (26)" python3 tests/test_agents.py
echo "== 5. JavaScript"
t "app build + syntax" node src/build.js
t "G1 engine syntax" node --check g1/deckd.mjs
for f in tools/*.html g1/*.html byte/app/src/main/assets/byte-pet.html; do
  t "script syntax $f" node -e "const s=require('fs').readFileSync('$f','utf8');const re=/<script(?![^>]*src)[^>]*>([\s\S]*?)<\/script>/g;let m;while((m=re.exec(s)))new Function(m[1]);"
done
echo "== 6. Shell scripts"
for f in install.sh termux/nexus; do t "bash syntax $f" bash -n "$f"; done
t "sh syntax boot script" sh -n termux/boot-nexus.sh
echo "== 7. nexus command, real run in a throwaway HOME"
H=$(mktemp -d); mkdir -p "$H/bin"; cp -r "$ROOT" "$H/nexus-grid"; rm -rf "$H/nexus-grid/.git"
N="env HOME=$H PREFIX=$H NO_COLOR=1 NEXUS_HOME=$H/nexus-grid bash $ROOT/termux/nexus"
$N start >/tmp/nc-start.log 2>&1
t "nexus start: bridge+ghost+web up" bash -c "$N status | grep -c '●' | grep -q 3"
URL=$($N open 2>/dev/null | tail -1)
t "nexus open: pairing link carries both tokens" python3 -c "
import base64,json,sys;u=sys.argv[1];p=u.split('#pair=')[1];d=json.loads(base64.urlsafe_b64decode(p+'='*(-len(p)%4)))
assert d['b']==open('$H/.nexus/token').read().strip() and d['g']==open('$H/.ghost/token').read().strip()" "$URL"
t "nexus start twice: no duplicates" bash -c "$N start | grep -c 'already running' | grep -q 3"
echo "== 8. Security: tokens required, loopback only"
t "bridge refuses no token" bash -c "curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8787/sys | grep -q 401"
t "GHOST refuses no token" bash -c "curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8790/status | grep -q 401"
t "nothing listens beyond 127.0.0.1" python3 -c "
rows=[l.split() for l in open('/proc/net/tcp').read().splitlines()[1:]]
lis=[(r[1].split(':')) for r in rows if r[3]=='0A']
ports={int(p,16):a for a,p in lis if int(p,16) in (8787,8790,8080)}
assert len(ports)==3, ports
assert all(a=='0100007F' for a in ports.values()), ports
print(ports)"
echo "== 9. Stress: 12 GHOST requests at once"
GT=$(cat $H/.ghost/token)
t "GHOST survives 12 parallel requests" bash -c "for i in \$(seq 12); do curl -s -H 'X-Ghost-Token: $GT' http://127.0.0.1:8790/status -o /dev/null -w '%{http_code}\n' & done; wait" 
t "GHOST still healthy after" bash -c "curl -s http://127.0.0.1:8790/ping | grep -q GHOST"
$N stop >/dev/null 2>&1; sleep 1
t "nexus stop: everything down" bash -c "$N status | grep -c '○' | grep -q 6"
echo "== 10. Every local link in the app points at a real file"
t "no broken links" python3 - <<'PY'
import re,os,sys
s=open('index.html').read()
refs=set(re.findall(r"(?:href=\"|f:'|,')((?:tools|g1|docs|prompts|robot)/[^\"']+)",s))
missing=[r for r in refs if not os.path.exists(r)]
print(len(refs),'links checked, missing:',missing); sys.exit(1 if missing or len(refs)<17 else 0)
PY
rm -rf "$H"
echo; echo "$P passed, $F failed"; [ $F -eq 0 ]
