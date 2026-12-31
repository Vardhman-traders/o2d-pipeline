import json,sys,time,urllib.request as u
from pathlib import Path
from playwright.sync_api import sync_playwright
B='http://127.0.0.1:8020'; OUT=Path('D:/o2d-pipeline/Claude outputs/stage0-baseline/screens')
def tok(n,p='Demo-Pass-123'):
    return json.loads(u.urlopen(u.Request(B+'/auth/login',data=json.dumps({'username':n,'password':p}).encode(),headers={'Content-Type':'application/json'})).read())['access_token']
ADMIN=lambda: tok('admin','Local-Admin-123')
q=lambda s,n=0: f"(()=>{{const e=[...document.querySelectorAll({json.dumps(s)})].filter(x=>x.offsetParent!==null)[{n}];if(!e)throw new Error('missing '+{json.dumps(s)});e.click()}})()"
txt=lambda s,t: f"(()=>{{const e=[...document.querySelectorAll({json.dumps(s)})].filter(x=>x.offsetParent!==null&&x.textContent.trim().startsWith({json.dumps(t)}))[0];if(!e)throw new Error('missing text '+{json.dumps(t)});e.click()}})()"
CLOSEDLG="document.querySelectorAll('dialog[open]').forEach(d=>d.close())"
INV="""(()=>{const vis=e=>{const r=e.getBoundingClientRect(),c=getComputedStyle(e);return r.width>0&&r.height>0&&c.visibility!='hidden'};
const lab=e=>{const l=e.labels&&e.labels[0]||e.closest('.field')&&e.closest('.field').querySelector('label');return (e.getAttribute('aria-label')||l&&l.textContent||e.placeholder||e.title||e.id||e.name||'').replace(/\\s+/g,' ').trim().slice(0,70)};
const u=(a)=>[...new Set(a.filter(Boolean))];
const T=e=>(e.textContent.replace(/\\s+/g,' ').trim()||e.getAttribute('aria-label')||e.title||e.id||'').slice(0,60);
const inRow=e=>!!e.closest('tbody tr');
return {buttons:u([...document.querySelectorAll('button,a[href],a[onclick],[role=button],span[onclick],div[onclick]')].filter(e=>vis(e)&&!inRow(e)).map(T)).slice(0,70),rowButtons:u([...document.querySelectorAll('tbody tr button,tbody tr a')].filter(vis).map(T)).slice(0,14),
fields:u([...document.querySelectorAll('input:not([type=hidden]),select,textarea')].filter(e=>vis(e)&&!inRow(e)).map(e=>lab(e)+(e.tagName=='SELECT'?' (choice)':''))).slice(0,60),
tables:[...document.querySelectorAll('table')].filter(vis).map(t=>[...t.querySelectorAll('thead th')].map(x=>x.textContent.replace(/[⇅▲▼↕]/g,'').trim()).filter(Boolean).join(' | ')).filter(Boolean).filter((x,i,a)=>a.indexOf(x)==i).slice(0,10)}})()"""
import extra as tours
def main(key):
    T=tours.T[key]; log=[]; inv={}; missing=[]; shots=0
    with sync_playwright() as p:
        b=p.chromium.launch(args=['--use-fake-ui-for-media-stream','--use-fake-device-for-media-stream'])
        for sess in T:
            c=b.new_context(viewport={'width':1440,'height':900},geolocation=sess.get('geo'),permissions=['geolocation','camera'] ,accept_downloads=True)
            t=sess['token']() if sess.get('token') else None
            if t: c.add_init_script(f"if(!sessionStorage.getItem('vt_token'))sessionStorage.setItem('vt_token',{json.dumps(t)})")
            pg=c.new_page(); pg.set_default_timeout(8000); cur=['open']
            pg.on('dialog',lambda d:d.dismiss())
            pg.on('pageerror',lambda e:log.append((key,cur[0],'pageerror',str(e)[:200])))
            pg.on('console',lambda m:log.append((key,cur[0],'console',m.text[:200])) if m.type=='error' else None)
            pg.on('requestfailed',lambda r:log.append((key,cur[0],'requestfailed',r.url[:140]+' '+str(r.failure))))
            def settle(ms=350):
                try: pg.wait_for_load_state('networkidle',timeout=5000)
                except Exception: pass
                pg.wait_for_timeout(ms)
            pg.goto(B+sess['url']); settle(900)
            for step in sess['steps']:
                name,js=step[0],step[1]; cur[0]=name
                try:
                    if js: pg.evaluate(js)
                    settle(step[3] if len(step)>3 else 350)
                except Exception as e: missing.append((name,str(e).split('\n')[0][:160])); continue
                if not name.startswith('_'):
                    inv[name]=pg.evaluate(INV)
                    for w,h in ((1440,900),(390,844)):
                        pg.set_viewport_size({'width':w,'height':h}); pg.evaluate('window.scrollTo(0,0)'); pg.wait_for_timeout(220)
                        try: pg.screenshot(path=str(OUT/f"{key}__{name}__{w}.png"),full_page=True,animations='disabled'); shots+=1
                        except Exception as e: missing.append((name+str(w),str(e)[:100]))
                    ov=pg.evaluate("document.documentElement.scrollWidth-innerWidth")
                    if ov>1: log.append((key,name,'sideways-scroll-390',f'{ov}px'))
                    pg.set_viewport_size({'width':1440,'height':900})
                if len(step)>2 and step[2]:
                    try: pg.evaluate(step[2])
                    except Exception as e: missing.append(('after '+name,str(e)[:100]))
            c.close()
        b.close()
    json.dump({'log':log,'missing':missing,'shots':shots,'inv':inv},open(f'{key}.json','w'),indent=1)
    print(key,'shots',shots,'missing',missing)
sys.modules['tour']=sys.modules['__main__']
if __name__=='__main__': main(sys.argv[1])
