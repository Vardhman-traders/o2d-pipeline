import json,sys,urllib.request as u,datetime as D,re
from pathlib import Path
from playwright.sync_api import sync_playwright
from __main__ import *
B='http://127.0.0.1:8020';OUT=Path('D:/o2d-pipeline/Claude outputs/stage0-baseline/samples')
def req(m,p,b=None,t=''):
    return u.urlopen(u.Request(B+p,method=m,data=json.dumps(b).encode() if b is not None else None,headers={'Content-Type':'application/json','Authorization':'Bearer '+t}),timeout=60).read()
A=json.loads(req('POST','/auth/login',{'username':'admin','password':'Local-Admin-123'}))['access_token'];d=D.date.today();bad=[];ok=[]
def http(name,m,p):
    try: x=req(m,p,None,A);(OUT/name).write_bytes(x);ok.append(name)
    except Exception as e: bad.append((name,str(e)[:150]))
def server():
    fr=d-D.timedelta(days=40)
    for k in "godown-pending shop-dispatch-pending godown-dispatch-pending receiving-pending cartage-detail cartage-by-employee godown-received-cash shop-received-cash received-bank received-other-all".split():
        for e in ('pdf','xlsx'): http(f'orders-report-{k}.{e}','GET',f'/o2d/reports/{k}.{e}'+(f'?date_from={fr}&date_to={d}'+('&delivered_by=Amit' if k=='cartage-detail' else '') if 'pending' not in k else ''))
    http('dashboard-overview.xlsx','GET',f'/admin/export.xlsx?date_from={d-D.timedelta(days=29)}&date_to={d}')
    http('dashboard-all-orders.xlsx','GET','/admin/orders/search.xlsx?sort=order_date&dir=desc')
    http('setup-export-all.zip','GET','/admin/data/export.zip')
    for e in 'orders users payments tasks purchases purchases_pf decor_clients decor_payments decor_expenses decor_items decor_photos decor_quotations att_employees att_attendance att_advances checklists'.split():
        for f in ('csv','xlsx'): http(f'setup-import-template-{e}.{f}','GET',f'/admin/bulk/{e}/template.{f}')
    for k in ('attendance','salary'):
        for f in ('pdf','zip'): http(f'attendance-team-{k}.{f}','GET',f'/attendance/owner/pdf?kind={k}&year={d.year}&month={d.month}&format={f}')
    try:
        print(req('POST','/o2d/daily-reports/run',None,A)[:200])
        for r in json.loads(req('GET','/o2d/daily-reports',None,A))['reports']: http('daily-'+re.sub(r'\W+','_',r['person'])+'.pdf','GET',f"/o2d/daily-reports/{r['key']}.pdf")
    except Exception as e: bad.append(('daily',str(e)[:150]))
def browser():
    with sync_playwright() as p:
        b=p.chromium.launch();c=b.new_context(viewport={'width':1440,'height':900},accept_downloads=True)
        c.add_init_script(f"sessionStorage.setItem('vt_token',{json.dumps(A)});window.print=()=>{{window.__printed=1}}")
        def page(url):
            g=c.new_page();g.set_default_timeout(15000);g.goto(B+url);g.wait_for_load_state('networkidle');g.wait_for_timeout(900);return g
        def dl(g,name,js):
            try:
                with g.expect_download(timeout=25000) as x: g.evaluate(js)
                x.value.save_as(OUT/name);ok.append(name)
            except Exception as e: bad.append((name,str(e).split('\n')[0][:150]))
        def pr(g,name,js,wait=700):
            try:
                if js: g.evaluate(js);g.wait_for_timeout(wait)
                g.pdf(path=str(OUT/name),prefer_css_page_size=True,format='A4',print_background=True);ok.append(name)
            except Exception as e: bad.append((name,str(e).split('\n')[0][:150]))
        g=page('/payments/');dl(g,'payments-transactions.xlsx','exportFilteredExcel()')
        try:
            with c.expect_page() as w: g.evaluate('exportFilteredPDF()')
            w.value.wait_for_timeout(500);pr(w.value,'payments-transactions-print.pdf',None)
        except Exception as e: bad.append(('pay print',str(e)[:120]))
        g.evaluate("payTab('exp')");g.wait_for_timeout(1500)
        dl(g,'payments-regular-expenses.pdf','void expExportPdf()');dl(g,'payments-regular-expenses.xlsx','expExportExcel()');dl(g,'payments-regular-expenses.csv','expExportCsv()')
        g=page('/purchase/');dl(g,'purchase-date-report.pdf',"(()=>{document.getElementById('reportBtn').click();document.getElementById('reportDate').value='%s';document.getElementById('reportDate').dispatchEvent(new Event('change',{bubbles:true}));document.getElementById('generateReportBtn').click()})()"%d)
        g.close();g=page('/purchase/');g.evaluate("document.getElementById('fabAdd').click()")
        import fitz;pm=fitz.Pixmap(fitz.csRGB,fitz.IRect(0,0,600,400));pm.clear_with(180);png=pm.tobytes('png')
        g.set_input_files('#galleryInput',[{'name':'a.png','mimeType':'image/png','buffer':png},{'name':'b.png','mimeType':'image/png','buffer':png}]);g.wait_for_timeout(1500)
        dl(g,'purchase-photos.pdf',"document.getElementById('downloadPdfBtn').click()")
        g=page('/decor/');g.evaluate("switchTab('clients')");g.wait_for_timeout(500)
        id=g.evaluate("document.querySelector('#panel-clients [onclick*=openPartyLedger]').getAttribute('onclick')");dl(g,'decor-party-ledger.pdf',f"void ({id.split(';')[0]})");g.wait_for_timeout(800)
        id=g.evaluate("(document.querySelector('[onclick*=openAdminLedger]')||{getAttribute(){return ''}}).getAttribute('onclick')")
        dl(g,'decor-admin-ledger.pdf',f"void ({id.split(';')[0]})") if id else bad.append(('admin ledger','no button'))
        g=page('/decor/quotation.html');pr(g,'decor-quotation-print.pdf',"(()=>{q_client.value='Demo Client';q_mobile.value='9800000000';document.querySelector('.d').value='Wallpaper';const q=document.querySelector('.q'),m=document.querySelector('.m');q.value=3;m.value=1200;q_cgst.value=9;q_sgst.value=9;cr(q);quickPrint()})()",1200)
        g=page('/attendance/dashboard.html');v="ALL_EMPS.find(x=>/^VAL Rahul/.test(x.name))"
        g.evaluate("showTab('report')");g.wait_for_timeout(700);g.evaluate(f"(()=>{{const e={v};pickEmp(e.name,e.role);reloadReport()}})()");g.wait_for_timeout(1500)
        dl(g,'attendance-month-one.xlsx','exportMonthOne()');dl(g,'attendance-month-all.xlsx','exportMonthAll()');dl(g,'attendance-full-month.xlsx','exportFullMonth()');dl(g,'attendance-month-one.csv','downloadCSV()')
        pr(g,'attendance-month-one-print.pdf','downloadPDF()')
        g.evaluate("document.body.classList.remove('print-rep');showMonthlySub('salary')");g.evaluate(f"(()=>{{const e={v};pickSalCalcEmp(e.name,e.role);loadSalaryReport()}})()");g.wait_for_timeout(1800)
        dl(g,'attendance-salary-one.xlsx','exportSalOne()');dl(g,'attendance-salary-all.xlsx','exportSalAll()');dl(g,'attendance-salary-one.csv','downloadSalCSV()');pr(g,'attendance-salary-slip-print.pdf','printSalarySlip()')
        b.close()
{'s':server,'b':browser}[sys.argv[1]]()
print(sys.argv[1],'saved',len(ok),'FAILED',bad)
