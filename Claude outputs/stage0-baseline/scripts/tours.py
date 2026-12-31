from __main__ import tok,ADMIN,q,txt,CLOSEDLG
tab=lambda t:txt('.module-tabs .subtab',t)
home="document.querySelector('#homeBtn').click()"
sub=lambda t:txt('#panel .subtab',t)
def view(v): return f"adminSwitchView('{v}')"
hide="document.querySelectorAll('[id$=_editCard]').forEach(e=>e.style.display='none')"
E=lambda s:q(s)
mc="document.querySelectorAll('.modal-backdrop.open,.modal-overlay.open').forEach(m=>m.classList.remove('open'))"
T={
'portal':[
 {'url':'/','steps':[['login',None],['login-wrong-password',"(()=>{const i=document.querySelectorAll('.login-screen input');i[0].value='nobody';i[1].value='x';document.querySelector('.login-screen button[type=submit]').click()})()",None,700]]},
 {'url':'/','token':ADMIN,'steps':[['home-admin',None],['change-password',"showChangePassword(false)","route()"]]},
 {'url':'/','token':lambda:tok('demo_shop'),'steps':[['home-shop',None],['request-access',"document.querySelector('#requestMoreBtn')?document.querySelector('#requestMoreBtn').click():openAccessRequest()"]]},
 {'url':'/','token':lambda:tok('val_staff'),'steps':[['home-staff',None]]},
 {'url':'/','token':lambda:tok('val_ea'),'steps':[['home-manager',None]]},
],
'dashboard':[{'url':'/','token':ADMIN,'steps':[
 ['overview',"document.querySelector('#tileDashboard').click()",None,1200],
 ['overview-filter-open',q('.multiselect-btn'),"document.body.click()"],
 ['overview-drilldown',"openDrilldown('Closed orders',{stage:'Closed'})",CLOSEDLG,900],
 ['all-orders',tab('All orders'),None,900],
 ['all-orders-add',"(async()=>{const o=await api('/admin/orders/filter-options').catch(()=>({}));const b=[...document.querySelectorAll('button')].find(x=>/add order|new order/i.test(x.textContent));if(!b)throw new Error('no add button');b.click()})()",CLOSEDLG,700],
 ['order-detail',"openOrderDetail(150)",CLOSEDLG,900],
 ['order-edit',"(()=>{const b=[...document.querySelectorAll('#ordersTable button')].find(x=>/edit/i.test(x.textContent+x.title+(x.getAttribute('aria-label')||'')));if(!b)throw new Error('no edit');b.click()})()",CLOSEDLG,700],
]}],
'setup':[{'url':'/','token':ADMIN,'steps':[
 ['members',"document.querySelector('#tileSetup').click()",None,800],
 ['members-add',"[...document.querySelectorAll('#panel button')].find(x=>/^(\\+ )?Add member/i.test(x.textContent.trim())).click()",CLOSEDLG],
 ['lists',tab('Dropdown values'),None,800],
 ['lists-add',"[...document.querySelectorAll('#panel button')].find(x=>/^\\+? ?Add/i.test(x.textContent.trim())).click()",CLOSEDLG],
 ['access-by-role',tab('Access & permissions'),None,900],
 ['access-all-sections-open',"document.querySelectorAll('#panel details:not([open]) > summary, #panel [aria-expanded=false]').forEach(e=>e.click())",None,1500],
 ['weekly-off',tab('Weekly off')],['module-settings',tab('Module settings'),None,700],['whatsapp',tab('WhatsApp'),None,700],['order-changes',tab('Order changes'),None,700],
 ['data-import',tab('Data'),None,700],['data-export',sub('Export & backup'),None,700],['data-cleanup',sub('Clean-up'),None,700]]}],
'orders':[
 {'url':'/sales/','token':ADMIN,'steps':[
  ['overview',view('overview'),None,900],['overview-filters',"toggleCc_(document.getElementById('overview_filterToggle'))"],
  ['overview-reports',"document.querySelectorAll('#overview_reportsCard>h2,#overview_dailyCard>h2').forEach(h=>toggleCc_(h))","toggleCc_(document.getElementById('overview_filterToggle'))"],
  ['overview-missing',"toggleCc_(document.querySelector('#overview_missingBody').parentNode.querySelector('h2'))","toggleCc_(document.querySelector('#overview_missingBody').parentNode.querySelector('h2'))"],
  ['missing-entry',"openMissingEntry_('Invoice','2026-27',5)","closeMissingEntry_()"],
  ['order-details',q('#overview_board .ov-ocard'),"closeOrderModal()",700],
  ['shop',view('shop'),None,900],['shop-missing-open',"toggleCc_(document.querySelector('#shop_missingBody').parentNode.querySelector('h2'))"],
  ['shop-edit',q('#shop_ordersBody [onclick*=OpenEdit]'),hide],['shop-datepicker',"openDatePicker('shop_orderRcvdDate')","closeDatePicker()"],
  ['search-results',"(()=>{document.getElementById('topbar_searchDcNo').value='1';topbarSearch()})()","closeTopbarSearch()",800],
  ['godown',view('godown'),None,900],['godown-edit',q('#godown_pendingBody [onclick*=OpenEdit]'),hide],
  ['shop-dispatch',view('shop_dispatch'),None,900],['shop-dispatch-edit',q('#dispatch_pendingBody [onclick*=OpenEdit]'),hide],
  ['godown-dispatch',view('godown_dispatch'),None,900],['godown-dispatch-edit',q('#dispatch_pendingBody [onclick*=OpenEdit]'),hide],
  ['_tick',"bulkSelectAll_('dispatch',true)"],['bulk-mark-done',"bulkOpen_('dispatch')","document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}))"],
  ['receiving',view('receiving'),None,900],['receiving-edit',q('#receiving_pendingBody [onclick*=OpenEdit]'),hide],
  ['cartage',view('cartage'),None,900],['cartage-edit',"document.querySelector('#cartage_body button').click()",hide],
  ['cashier',view('cashier'),None,900],['cashier-confirm',q('#cashier_pendingBody button'),hide]]},
 {'url':'/sales/','token':lambda:tok('demo_godown'),'steps':[['as-godown-staff',None,None,900]]},
 {'url':'/sales/','token':lambda:tok('val_staff'),'steps':[['no-access',None,None,900]]}],
'payments':[{'url':'/payments/','token':ADMIN,'steps':[
  ['transactions',None,None,1200],['more-filters',"toggleMoreFilters()","toggleMoreFilters()"],
  ['new-entry',"document.getElementById('entryToggleBtn').click()","document.getElementById('entryToggleBtn').click()"],
  ['add-party',"document.getElementById('addPartyToggleBtn').click()","document.getElementById('addPartyToggleBtn').click()"],
  ['edit-entry',q('[onclick^=openEditModal]'),"closeEditModal()"]]
  +[[f'tab-{i}',f"(()=>{{const o=document.getElementById('statusFilter').options[{i}];if(!o)throw new Error('none');setStatusTab(o.value)}})()",None,600] for i in range(1,9)]
  +[['regular-expenses',"payTab('exp')",None,1000],['add-expense',"expOpenAdd('Expense')","expCloseAdd()"],['add-money',"expOpenAdd('Topup')","expCloseAdd()"],
  ['cancel-entry',q('[onclick^=expOpenVoid]'),"document.getElementById('expVoidModal').classList.remove('open')"],['upload-challan',"payTab('ch')",None,900],['challan-filters',"toggleChFilters()"]]},
 {'url':'/payments/','token':lambda:tok('val_cashier'),'steps':[['as-cashier',None,None,1000]]}],
'delegation':[
 {'url':'/delegation/','token':ADMIN,'steps':[['my-tasks',None,None,1200],['bell',"toggleBell()","toggleBell()",600]]
  +[[n,f"switchTab('{t}')",None,900] for n,t in (('all-pending','allpending'),('all-tasks','all'),('my-week','week'),('extra-work','extra'),('scoreboard','scoreboard'),('my-checklist','chkmine'),('calendar','chkcal'),('manage-checklists','chkmanage'))]
  +[['checklist-form',"chkOpenForm(null)","chkCloseForm()"],['extra-work-form',"openExtraWorkModal()","closeExtraWorkModal()"],['_all',"switchTab('allpending')",None,800],
   ['edit-task',q('[onclick^=openEditTask]'),"closeEditTask()"],['revise-date',q('[onclick^=openExtendModal]'),"closeExtendModal()"],['review-task',q('[onclick^=openReviewModal]'),"closeReviewModal()"]]},
 {'url':'/delegation/','token':lambda:tok('demo_asha'),'steps':[['as-staff',None,None,1000],['complete-task',q('[onclick^=openCompleteModal]'),"closeCompleteModal()"]]}],
'purchase':[{'url':'/purchase/','token':ADMIN,'steps':[['list',None,None,1200],['new-entry',"document.getElementById('fabAdd').click()","document.getElementById('addClose').click()",600],
  ['details',"openDetail(document.querySelector('[data-uid]').dataset.uid)","document.getElementById('detailClose').click()",600],
  ['filters',"document.getElementById('filterOpenBtn').click()","document.getElementById('filterClose').click()",600],['date-report',"document.getElementById('reportBtn').click()",None,600]]}],
'decor':[{'url':'/decor/','token':ADMIN,'steps':
  [['dashboard',None,None,1500],['stat-popup',"document.querySelector('[onclick^=openStatModal]').click()","closeModal('statModal')",600],['add-client',"openAddClientModal()","closeModal('addClientModal')"]]
  +[[t,f"(()=>{{if(!document.querySelector('[data-tab={t}]'))throw new Error('no tab {t}');switchTab('{t}')}})()",None,1100] for t in ('clients','completed','quotations','photos','staff','gp','ledger','settings')]
  +[['_c',"switchTab('clients')",None,500],['client-detail',"document.querySelector('#panel-clients [onclick*=openClientDetail]').click()",None,1000],['payment-form',"document.querySelector('[onclick*=openPaymentModal]').click()","closeModal('addPaymentModal')",500],
   ['client-photos',"document.querySelector('[onclick*=openPhotosModal]').click()","closeModal('photosModal')",600],['revise-contract',"document.querySelector('[onclick*=openReviseModal]').click()","closeModal('reviseModal');closeModal('clientDetailModal')",500],
   ['_l',"switchTab('ledger')",None,800],['party-ledger',"document.querySelector('[onclick*=blOpenLedger2]').click()","closeModal('bl2Modal')",900]]},
 {'url':'/decor/','token':lambda:tok('val_ravi'),'steps':[['as-staff',None,None,1200]]},
 {'url':'/decor/quotation.html','token':ADMIN,'steps':[['quotation-builder',None,None,900],['quotation-preview',"(()=>{document.getElementById('q_client').value='Demo Client';document.getElementById('q_mobile').value='9800000000';const r=document.querySelector('.d');r.value='Wallpaper';const q=document.querySelector('.q'),m=document.querySelector('.m');q.value=3;m.value=1200;cr(q);const d={};showPreview&&quickPrint.toString();window.print=()=>{};quickPrint()})()",None,900]]}],
'attendance':[{'url':'/attendance/dashboard.html','token':ADMIN,'steps':
  [['today',None,None,1500],['manual-checkout',q('[onclick^=openCheckoutModal]'),"closeCheckoutModal()"],['fix-punch',q('[onclick^=openFixToday]'),"closeMforms()",600],
  ['monthly',"showTab('report')",None,700],['monthly-report',"(()=>{const e=ALL_EMPS.find(x=>/^VAL Rahul/.test(x.name));pickEmp(e.name,e.role);reloadReport()})()",None,1200],['monthly-salary',"showMonthlySub('salary')",None,600],
  ['salary-calculated',"(()=>{const e=ALL_EMPS.find(x=>/^VAL Rahul/.test(x.name));pickSalCalcEmp(e.name,e.role);loadSalaryReport()})()",None,1200],
  ['salary',"showTab('salary')",None,900],['salary-form',q('.sal-tile'),"closeMforms()",500],['set-pin',"showSalarySub('pin')",None,700],['pin-form',"openPinForm(0)","closeMforms()",400],
  ['advance',"showTab('advance')",None,900],['advance-add',"showAdvanceSub('add')",None,600],['advance-form',"openAdvanceForm(0)","closeMforms()",400],
  ['streak',"showTab('streak')",None,700],['streak-result',"loadStreak(1)",None,900],['employees',"showTab('emps')",None,900],['employees-open',"document.querySelectorAll('#panel-emps [aria-expanded=false],#p-emps [aria-expanded=false],[id*=emps] .cc.collapsed>h2,[id*=emps] .collapsed > *:first-child').forEach(e=>e.click())",None,500],['add-employee',"openMform('mf-emp')","closeMforms()",400],
  ['work-places',"openPlaces(0)","closeMforms()",500],['face-photos',"openFaces(0)","closeFaces()",600]]},
 {'url':'/attendance/','geo':{'latitude':28.7004323,'longitude':77.1288457},'steps':[['staff-page',None,None,1500],['staff-salary',"openSalary()","closeSalary()",500],['staff-camera',"startMark()",None,1500],['staff-after-photo',"captureLivePhoto()",None,2500]]}],
}
