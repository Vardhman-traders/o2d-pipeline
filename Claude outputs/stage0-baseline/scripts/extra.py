from tours import *
import json,urllib.request as u
B='http://127.0.0.1:8020'
def rpc(p,b,t): return json.loads(u.urlopen(u.Request(B+p,data=json.dumps(b).encode(),headers={'Content-Type':'application/json','Authorization':'Bearer '+t})).read())
A=ADMIN()
print(str(rpc('/attendance/owner/rpc',{'action':'setEmployeePIN','args':['','VAL Rahul','4321']},A))[:100])
va=lambda:tok('val_accounts')
T={
'xportal':[{'url':'/','token':lambda:tok('demo_receiving'),'steps':[['forced-password-change',None]]},
 {'url':'/','token':ADMIN,'steps':[['_s',"document.querySelector('#tileSetup').click()",None,700],['member-edit',"[...document.querySelectorAll('#panel tbody button')].find(x=>x.textContent.trim()=='Edit').click()",CLOSEDLG],['member-reset-password',"[...document.querySelectorAll('#panel tbody button')].find(x=>/Reset/.test(x.textContent)).click()",CLOSEDLG]]
 +[['lists-'+n,"(()=>{document.querySelectorAll('.module-tabs .subtab')[1].click()})()",None,500] for n in ()]
 +[['_l',"document.querySelectorAll('.module-tabs .subtab')[1].click()",None,700]]+[['lists-group-'+str(i),f"document.querySelectorAll('#panel .subtab, #panel .picker-groups button')[{i}].click()",None,600] for i in range(1,6)]}
 ],
'xorders':[{'url':'/sales/','token':va,'steps':[['view-only-first-screen',None,None,900],['view-only-cartage',view('cartage'),None,800]]},
 {'url':'/sales/','token':ADMIN,'steps':[['_o',view('overview'),None,900],['_open',"document.querySelectorAll('#overview_board .ov-col')[0].querySelector('.ov-ocard').click()",None,600],['_send',"document.querySelector('#ovRemind button').click()",'closeOrderModal()',900],
  ['reminder-popup',view('godown'),None,1200],['photos-popup',"openPhotos_(1)","document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}))",600],['_c',view('cashier'),None,800],['cashier-correct-or-undo',"(()=>{const b=document.querySelector('#cashier_confirmedBody button');if(!b)throw new Error('none');b.click()})()",hide,500],
  ['debug-info',"loadDebugInfo()",None,600]]}],
'xmods':[{'url':'/delegation/','token':ADMIN,'steps':[['_w',"switchTab('week')",None,800],['my-week-person',"(()=>{const s=document.getElementById('weeklyStaffSelect');s.selectedIndex=2;s.dispatchEvent(new Event('change'))})()",None,900],['_c',"switchTab('chkcal')",None,800],['calendar-day',"chkShowDay(new Date().toISOString().slice(0,10))",None,500],['_m',"switchTab('chkmanage')",None,700],['checklist-edit',"chkOpenForm(0)","chkCloseForm()",500]]},
 {'url':'/delegation/','token':lambda:tok('demo_manager'),'steps':[['as-manager',None,None,900]]},
 {'url':'/delegation/','token':lambda:tok('demo_asha'),'steps':[['_k',"switchTab('chkmine')",None,900],['checklist-not-done',"document.querySelector('[onclick^=chkNotDone]').click()","chkCloseMark()",400]]},
 {'url':'/purchase/','token':ADMIN,'steps':[['purchase-edit',"openEditEntry(document.querySelector('[data-uid]').dataset.uid)",None,600]]},
 {'url':'/purchase/','token':va,'steps':[['purchase-view-only',None,None,900]]},
 {'url':'/payments/','token':va,'steps':[['payments-as-accounts',None,None,1000]]},
 {'url':'/payments/','token':ADMIN,'steps':[['_e',"payTab('exp')",None,900],['expense-edit',"document.querySelector('[onclick^=expOpenEdit]').click()","expCloseAdd()",500]]},
 {'url':'/decor/','token':va,'steps':[['decor-view-only',None,None,1200]]},
 {'url':'/decor/','token':ADMIN,'steps':[['_c',"switchTab('clients')",None,500],['_d',"document.querySelector('#panel-clients [onclick*=openClientDetail]').click()",None,900],['decor-edit-payment',"document.querySelector('[onclick*=openEditPayment]').click()",None,500],['_g',"location.reload()",None,1500],['decor-staff-clients',"(()=>{switchTab('staff');setTimeout(()=>document.querySelector('[onclick*=openStaffEntries]').click(),700)})()",None,1700],['decor-gp-loaded',"(()=>{switchTab('gp');setTimeout(()=>loadGP(),400)})()",None,1500]]}],
'xatt':[{'url':'/attendance/','geo':{'latitude':28.7004323,'longitude':77.1288457},'steps':[['_s',"openSalary()",None,700],['staff-salary-wrong-pin',"(()=>{const s=document.getElementById('salPickSel');s.value=[...s.options].find(o=>/VAL Rahul/.test(o.textContent)).value;salPin.value='9999';submitPin()})()",None,900],['staff-salary-shown',"(()=>{salPin.value='4321';submitPin()})()","closeSalary()",1300],
  ['_m',"startMark()",None,1500],['_p',"captureLivePhoto()",None,2500],['staff-name-chosen',"(()=>{const s=document.getElementById('empSelect');s.value=[...s.options].find(o=>/VAL EA/.test(o.textContent)).value;onNameSelect()})()",None,1000],['staff-after-submit',"submitAction()",None,2500]]},
 {'url':'/attendance/dashboard.html','token':ADMIN,'steps':[['owner-review-list',"(()=>{try{toggleReviews()}catch(e){}})()",None,900],['_e',"showTab('streak')",None,600],['streak-one-person',"openEmpStreak(0)",None,900],['_a',"showTab('advance')",None,700],['advance-one-person',"document.querySelector('[onclick^=openAdvanceHistory]').click()",None,700]]}]}
print(str(rpc('/attendance/owner/rpc',{'action':'setEmployeeSalary','args':['','VAL Rahul','18000']},A))[:100])
T['xfix']=[
 {'url':'/','token':ADMIN,'steps':[['_s',"document.querySelector('#tileSetup').click()",None,700],['_l',"document.querySelectorAll('.module-tabs .subtab')[1].click()",None,2500],['lists-orders-loaded',None,None,300]]},
 {'url':'/decor/','token':va,'steps':[['decor-owner-view-only',None,None,1200]]},
 {'url':'/payments/','token':ADMIN,'steps':[['order-changed-warning',"(()=>{const e=document.querySelector('[onclick^=openWarnModal]');if(!e)throw new Error('no warn row');e.click()})()",None,900]]},
 {'url':'/attendance/','geo':{'latitude':28.7004323,'longitude':77.1288457},'steps':[['_s',"openSalary()",None,700],['staff-salary-shown',"(()=>{const s=document.getElementById('salPickSel');s.value=[...s.options].find(o=>/VAL Rahul/.test(o.textContent)).value;salPin.value='4321';submitPin()})()",None,1500]]}]
