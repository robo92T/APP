/* BID QR transition UI: shared employee mobile / desktop and admin HR review. */
(()=>{
"use strict";
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const $=q=>document.querySelector(q);
let timer=null,sequence=0;
function stop(){if(timer){clearInterval(timer);timer=null;}sequence++;}
function fmt(ts){try{return new Date(ts).toLocaleString("sk-SK",{dateStyle:"short",timeStyle:"short"})}catch{return String(ts)}}
function labelStatus(s){return {pending:"Čaká na schválenie",approved:"Schválené HR",
 rejected:"Zamietnuté HR",open:"Odchod je otvorený",returned:"Návrat zaznamenaný",
 recorded:"Zaznamenané",needs_request:"Doplniť riadnu žiadosť"}[s]||s}
function eventName(a){return {in:"Príchod / návrat",out:"Odchod",break_start:"Odchod na obed",break_end:"Návrat z obeda"}[a]||a}
function historyTable(rows,admin=false){
 return '<div class="scroll"><table class="qr-history-table"><thead><tr>'+
 (admin?'<th>Zamestnanec</th>':'')+
 '<th>Čas</th><th>Prechod</th><th>Dôvod</th><th>Stav</th>'+
 (admin?'<th>Schválenie</th>':'')+'</tr></thead><tbody>'+
 (rows.map(r=>'<tr>'+
 (admin?'<td>'+esc(r.employee_name)+'</td>':'')+
 '<td>'+esc(fmt(r.at))+'</td><td>'+esc(eventName(r.action))+'</td>'+
 '<td>'+esc(r.reason_label)+'</td><td>'+esc(labelStatus(r.status))+'</td>'+
 (admin?'<td>'+(r.absence_id?
    '<span>'+esc(r.payroll_label||'Nezaradené')+'</span> '+
    (r.status==="pending"&&r.action==="out"?
       ((["doctor","accompany","doctor_unpaid","accompany_unpaid"].includes(r.payroll_kind)?
          '<button type="button" class="secondary mini" data-qr-classify="'+r.absence_id+'" data-treatment="'+(r.payroll_kind.endsWith("_unpaid")?"paid":"unpaid")+'">'+
             (r.payroll_kind.endsWith("_unpaid")?"Zmeniť na platené":"Zmeniť na neplatené")+'</button> ':'')+
         '<button type="button" class="secondary mini" data-qr-approve="'+r.absence_id+'">Schváliť</button> '+
         '<button type="button" class="secondary mini danger" data-qr-reject="'+r.absence_id+'">Zamietnuť</button>'):
      ''):'—')+'</td>':'')+'</tr>').join("")||
 '<tr><td colspan="'+(admin?'6':'4')+'">Zatiaľ bez QR prechodov.</td></tr>')+
 '</tbody></table></div>';
}
async function employee(api){
 stop();
 const ticket=sequence;
 // A QR route may be opened again while already active: remove stale
 // buttons/codes immediately so the user cannot issue with old state.
 const loading=$("#content");
 if(loading)loading.innerHTML='<section class="panel"><div class="notice">Načítavam aktuálny stav QR prechodu…</div></section>';
 const [catalog,state,history]=await Promise.all([
   api("/api/qr/catalog"),api("/api/me/qr/state"),api("/api/me/qr/history")]);
 if(ticket!==sequence)return;
 const root=$("#content");if(!root)return;
 const legacyReturn=state.open_reason&&!catalog.qr_reasons.some(r=>r.code===state.open_reason)?
     '<option value="'+esc(state.open_reason)+'">'+esc(state.open_reason_label||state.open_reason)+'</option>':"";
 const options=catalog.qr_reasons.map(r=>'<option value="'+esc(r.code)+'">'+esc(r.label)+'</option>').join("")+legacyReturn;
 const off=state.state==="off",onBreak=state.state==="break";
 const selected=state.open_reason||(onBreak?"lunch":"work");
 const desc=state.open_reason?"Rozpracovaná neprítomnosť: "+state.open_reason_label:
  (off?"Mimo pracoviska – pripravený príchod":onBreak?"Otvorená prestávka – pripravený návrat":"V práci – pripravený odchod");
 root.innerHTML='<section class="panel qr-employee-panel" id="qrPanel"><div class="section-top"><div><h3>Nový prechod · jednorazový QR</h3>'+
 '<p class="muted">Príchod, odchod, obed, lekár, sprevádzanie, služobne, OČR a ďalšie dôvody.</p></div></div>'+
 '<div class="notice" id="qrCurrentState">'+esc(desc)+'</div><div class="qr-form-grid">'+
 '<label class="field"><span>Smer prechodu</span><select id="qrDirection"><option value="out">Odchod</option><option value="in">Príchod / návrat</option></select></label>'+
 '<label class="field"><span>Dôvod prechodu</span><select id="qrReason">'+options+'</select></label></div>'+
 '<div class="actions"><button type="button" class="primary" id="qrCreate">Vygenerovať QR kód</button>'+
 '<button type="button" class="secondary" id="qrRefresh">Načítať stav</button></div>'+
 '<div id="qrCodeSlot" aria-live="polite"></div>'+
 '<p class="subtle">QR platí iba 30 sekúnd, na jednom schválenom termináli sa dá použiť len raz. '+
 'Zamestnanec volí dôvod prechodu. Platený/neplatený režim lekára a sprevádzania určuje HR.</p></section>'+
 '<section class="panel"><div class="section-top"><h3>Moje QR prechody</h3><span class="muted">Posledných 25 záznamov</span></div>'+
 historyTable(history)+'</section>';
 const direction=$("#qrDirection"),reason=$("#qrReason");
 direction.value=off||onBreak?"in":"out";
 reason.value=selected;
 // Return from an existing off-site exit must preserve the original reason.
 const fixedReturn=Boolean(state.open_reason||onBreak);
 const helper=document.createElement("p");
 helper.id="qrReasonHelp";
 helper.className="subtle";
 reason.closest(".qr-form-grid").after(helper);
 const update=()=>{
   const code=reason.value;
   // For fresh arrivals, the user must be allowed to choose a wage
   // classification. Never force "Práca" in a disconnected UI dropdown.
   reason.disabled=fixedReturn;
   if(fixedReturn){
     reason.value=state.open_reason||"lunch";
     direction.value="in";
     helper.textContent="Návrat musí uzavrieť otvorený odchod: "+(state.open_reason_label||"Obed")+". Dôvod nie je možné meniť až do návratu.";
   }else if(off){
     helper.textContent=direction.value==="in"?
       "Vyber dôvod príchodu. Zvolená mzdová zložka sa zapíše ako dôvod QR prechodu; na uznanie mzdy je potrebné schválenie HR.":
       "Zamestnanec je mimo pracoviska. Najprv treba zaznamenať príchod; odchod bez príchodu nebude prijatý.";
   }else{
     helper.textContent=direction.value==="out"?
       (code==="lunch"?"Začínaš obednú prestávku.":"Vyber dôvod odchodu – lekár, služobne, darovanie krvi a pod."):
       "Zamestnanec je už v práci. Ďalší príchod nie je povolený, najprv musí odísť.";
   }
 };
 update();
 direction.addEventListener("change",update);
 reason.addEventListener("change",update);
 $("#qrRefresh").onclick=()=>employee(api);
 $("#qrCreate").onclick=async()=>{
    const r=reason.value,dir=direction.value;
    let action=dir;
    if(r==="lunch")action=dir==="out"?"break_start":"break_end";
    const submit=$("#qrCreate"),slot=$("#qrCodeSlot");
    submit.disabled=true;
    try{
       const response=await api("/api/me/qr/issue",{method:"POST",
          body:JSON.stringify({action,reason:r})});
       if(ticket!==sequence)return;
       const deadline=new Date(response.expires_at).getTime();
       slot.innerHTML='<div class="qr-image-box"><div class="qr-image-frame"><img alt="Jednorazový QR kód pre čítačku BID" id="qrCodeImage"></div>'+
          '<strong>'+esc(eventName(action))+' – '+esc(response.reason_label)+'</strong>'+
          '<p id="qrExpiry" aria-live="polite">Platí 30 sekúnd</p>'+
          '<p class="subtle">Prilož mobil ku QR čítačke pri vstupe. Zápis nastane až po skenovaní.</p></div>';
       $("#qrCodeImage").src=response.image_data_url;
       if(timer)clearInterval(timer);
       let checking=false,lastPoll=0;
       timer=setInterval(async()=>{
           if(ticket!==sequence||!$("#qrCodeSlot")){stop();return;}
           const remaining=Math.max(0,Math.ceil((deadline-Date.now())/1000));
           const counter=$("#qrExpiry");
           if(counter)counter.textContent=remaining>0?"QR platí ešte "+remaining+" s":"QR vypršal – vytvor nový";
           if(remaining===0){if(timer)clearInterval(timer);timer=null;return;}
           if(checking||Date.now()-lastPoll<2700)return;
           checking=true;lastPoll=Date.now();
           try{
             const newState=await api("/api/me/qr/state");
             if(ticket!==sequence)return;
             if(newState.last_event?.at && (!state.last_event||newState.last_event.at!==state.last_event.at)){
               if(timer)clearInterval(timer);timer=null;
               slot.innerHTML='<div class="notice">✓ QR bol naskenovaný a prechod je v dochádzke zaznamenaný.</div>';
               setTimeout(()=>{if(ticket===sequence&&$("#qrPanel"))employee(api)},1200);
             }
           }catch{}finally{checking=false;}
       },1000);
    }catch(error){slot.textContent="QR sa nedá vytvoriť: "+error.message;}
    finally{if(ticket===sequence&&$("#qrCreate"))$("#qrCreate").disabled=false;}
 };
}
async function admin(api){
 stop();
 const ticket=sequence;
 const [catalog,rows,audit]=await Promise.all([api("/api/qr/catalog"),api("/api/qr/admin/history?limit=150"),api("/api/qr/admin/audit?limit=150")]);
 if(ticket!==sequence)return;
 const root=$("#content");if(!root)return;
 root.innerHTML='<div class="panel"><div class="section-top"><div><h3>QR prechody a mzdové dôvody</h3>'+
 '<p class="muted">Jeden zoznam pre administráciu, zamestnanca, čítačku a dochádzkovú databázu.</p></div>'+
 '<button type="button" class="secondary" id="qrAdminReload">Obnoviť</button></div>'+
 '<div class="notice">Fyzické QR pípnutie sa zaznamená okamžite. Sprevádzanie, lekár, darovanie krvi, služobné dôvody a iné '+
 'mzdové zložky nadobúdajú účinok vo výkaze až po schválení príslušnej neprítomnosti.</div>'+
 '<p class="subtle">Kódy majú platnosť '+Number(catalog.qr_expiry_seconds)+' sekúnd. Prechod dlhší než 16 hodín '+
 'alebo cez polnoc vyžaduje samostatnú žiadosť a kontrolu HR.</p>'+
 '<div class="qr-audit-summary">'+
   '<div><strong>'+Number(audit.summary.generated)+'</strong><span>Vygenerované QR</span></div>'+
   '<div><strong>'+Number(audit.summary.used)+'</strong><span>Úspešne naskenované QR</span></div>'+
   '<div><strong>'+Number(audit.summary.active)+'</strong><span>Ešte platné QR</span></div>'+
   '<div><strong>'+Number(audit.summary.expired_or_invalidated)+'</strong><span>Expirované alebo nahradené QR</span></div></div>'+
 '<h4>Naskenované QR – dochádzkové prechody</h4>'+
 (rows.length?historyTable(rows,true):
    '<div class="notice">Zatiaľ nebol na tomto serveri zaznamenaný žiadny úspešne naskenovaný QR prechod. '+
    'Automatické testy používajú oddelenú databázu a ich testovacie pípnutia sa tu nezobrazujú.</div>')+
 '<h4>História vygenerovaných QR kódov</h4>'+
 (audit.issued.length?
  '<div class="scroll"><table class="qr-history-table"><thead><tr><th>Zamestnanec</th><th>Vygenerované</th>'+
  '<th>Prechod</th><th>Dôvod</th><th>Platnosť do</th><th>Stav</th></tr></thead><tbody>'+
  audit.issued.map(x=>'<tr><td>'+esc(x.employee_name)+'</td><td>'+esc(fmt(x.issued_at))+
      '</td><td>'+esc(eventName(x.action))+'</td><td>'+esc(x.reason_label)+'</td>'+
      '<td>'+esc(fmt(x.expires_at))+'</td><td>'+esc(({used:"Naskenovaný",active:"Čaká na sken",expired:"Expirovaný / nahradený"})[x.state]||x.state)+'</td></tr>').join('')+
  '</tbody></table></div>':
  '<div class="notice">V produkčnej databáze zatiaľ nie je žiadny vygenerovaný QR kód. '+
  'Na vytvorenie skutočného záznamu musí zamestnanec otvoriť Nový QR prechod a vygenerovať kód. '+
  'Až jeho úspešné skenovanie terminálom zapíše dochádzku.</div>')+
 '<p class="subtle">Z bezpečnostných dôvodov sa v audite nezobrazujú samotné QR tokeny. '+
 'Zoznam obsahuje maximálne 150 najnovších záznamov, súhrn zahŕňa všetky v danej databáze.</p></div>';
 $("#qrAdminReload").onclick=()=>admin(api);
 root.querySelectorAll("[data-qr-classify]").forEach(b=>b.onclick=async()=>{
    const id=b.dataset.qrClassify, treatment=b.dataset.treatment;
    if(!confirm("Označiť túto neprítomnosť ako "+(treatment==="paid"?"platenú":"neplatenú")+"? Mzdové schválenie sa vykoná samostatne."))return;
    b.disabled=true;
    try{await api("/api/qr/admin/absences/"+id+"/classify",
         {method:"POST",body:JSON.stringify({treatment})});await admin(api);}
    catch(error){b.disabled=false;alert(error.message);}
 });
 root.querySelectorAll("[data-qr-approve],[data-qr-reject]").forEach(b=>b.onclick=async()=>{
   const id=b.dataset.qrApprove||b.dataset.qrReject,
         decision=b.dataset.qrApprove?"approve":"reject";
   if(!confirm((decision==="approve"?"Schváliť":"Zamietnuť")+" túto mzdovú neprítomnosť č. "+id+"?"))return;
   b.disabled=true;
   try{await api("/api/absences/"+id+"/"+decision,{method:"POST"});await admin(api);}
   catch(error){b.disabled=false;alert(error.message);}
 });
}
window.BIDQR={employee,admin,stop};
})();
