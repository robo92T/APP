/* HR/admin inline edit of monthly employee attendance, built on audited APIs. */
(function(){
  'use strict';
  const payrollKinds={
    business_trip:'Služobná cesta',service_errand:'Služobné dôvody',
    doctor:'Lekár',accompany:'Sprevádzanie',doctor_unpaid:'Lekár – neplatené',
    accompany_unpaid:'Sprevádzanie – neplatené',blood_donation:'Darovanie krvi',
    training:'Školenie',paid_leave:'Platené voľno',unpaid:'Neplatené voľno',
    ocr:'OČR',sick:'PN',wedding:'Svadba',funeral:'Pohreb',home_office:'Home office'
  };
  const absenceKinds={vacation:'Dovolenka',doctor:'Lekár',accompany:'Sprevádzanie',
    blood_donation:'Darovanie krvi',ocr:'OČR',sick:'PN',paid_leave:'Platené voľno',
    unpaid:'Neplatené voľno',maternity:'Materská',paternity:'Otcovská',
    parental:'Rodičovská',wedding:'Svadba',funeral:'Pohreb',training:'Školenie',
    business_trip:'Služobná cesta',service_errand:'Služobné dôvody',other:'Iná neprítomnosť'};
  const eventKinds={in:'Príchod',out:'Odchod',break_start:'Začiatok prestávky',break_end:'Koniec prestávky'};
  const minutes=key=>key==='saldo_min'||key.endsWith('_min');
  const localClock=value=>new Date(value).toLocaleString('sv-SE',{timeZone:'Europe/Bratislava'}).slice(0,16).replace(' ','T');
  const localDay=value=>new Date(value).toLocaleDateString('sv-SE',{timeZone:'Europe/Bratislava'});
  const options=(values,current)=>Object.entries(values).map(([v,label])=>'<option value="'+esc(v)+'" '+(current===v?'selected':'')+'>'+esc(label)+'</option>').join('');
  const defaultKind=field=>{
    const code=String(field||'').replace(/_min$/,'');
    return payrollKinds[code]?code:'doctor';
  };
  const eventKind=field=>field==='last_out'?'out':field==='break_min'?'break_start':'in';
  const clockValue=day=>day+'T08:00';

  window.bidOpenEmployeeEditor=async function(employeeId,sourceRows,opts={}){
    const person=sourceRows.find(p=>p.employee_id===employeeId);
    if(!person)return;
    const host=document.querySelector(opts.container||'#grDetail');
    if(!host)return;
    const settings=await api('/api/admin/attendance-settings');
    const mandatory=settings.require_reason!==false;
    editReasonRequired=mandatory;
    let month=opts.month||(groupReportState.mode==='day'?groupReportState.day.slice(0,7):groupReportState.month);
    let selectedDay=opts.day||(opts.inline?(localDate().slice(0,7)===month?localDate():month+'-01'):
      groupReportState.mode==='day'?groupReportState.day:(localDate().slice(0,7)===month?localDate():month+'-01'));
    let focusedField=opts.focus||'first_in',dayRows=[],activeEvents=[],activeWages=[],activeAbsences=[];
    let dirty=false,sequence=0,availableFields=[],scrollRequested=false;
    const close=()=>{host.innerHTML='';delete host.__bidSelectDay;if(dirty&&view==='groupReport')groupReportView()};
    const startShell=opts.inline?'<section class="gr-detail-sheet gr-detail-sheet-inline" aria-label="Osobný mesačný výkaz">'
      :'<div class="gr-detail-backdrop"><div class="gr-detail-sheet gr-detail-sheet-wide" role="dialog" aria-modal="true" aria-labelledby="grDetailTitle">';
    const endShell=opts.inline?'</section>':'</div></div>';
    host.innerHTML=startShell
      +'<div class="section-top"><div><span class="muted">OSOBNÝ DOCHÁDZKOVÝ VÝKAZ · ADMIN / HR</span><h3 id="grDetailTitle">'+esc(person.name)+'</h3>'
      +'<p>'+esc(person.personal_number)+' · '+esc(person.department||'Bez útvaru')+'</p></div>'
      +'<button id="grClose" class="secondary" type="button">'+(opts.inline?'↻ Obnoviť výkaz':'✕ Zavrieť')+'</button></div>'
      +'<div class="gr-detail-tools"><label class="field"><span>Mesiac</span><input id="grPersonMonth" type="month" value="'+esc(month)+'"></label>'
      +'<button id="grPersonPdf" type="button" class="secondary">Mesačný PDF výkaz</button></div>'
      +'<div id="grPersonSummary" class="gr-detail-metrics"></div><p class="subtle">Každý riadok predstavuje jeden kalendárny deň. Klikni na ľubovoľnú bunku a pridaj alebo oprav záznam v paneli pod tabuľkou. Zmeny sú auditované.</p>'
      +'<details class="gr-personal-chooser" id="grPersonalColumnPicker"><summary>Zobrazené stĺpce (rovnaké ako v hromadnom výkaze)</summary><div id="grPersonalColumns" class="gr-columns-grid"></div></details>'
      +'<div id="grPersonalTable" class="gr-personal-scroll">Načítavam dni…</div>'
      +'<div id="grPersonDayEditor" class="gr-day-editor"></div>'+endShell;
    const sheet=host.querySelector('.gr-detail-sheet');
    const active=()=>host.isConnected&&host.contains(sheet);
    host.querySelector('#grClose').onclick=opts.inline?()=>loadMonth():close;
    if(!opts.inline)host.querySelector('.gr-detail-backdrop').onclick=e=>{if(e.target.classList.contains('gr-detail-backdrop'))close()};
    host.querySelector('#grPersonMonth').onchange=e=>{
      if(!/^\d{4}-\d{2}$/.test(e.target.value))return;
      month=e.target.value;selectedDay=month+'-01';opts.onMonthChange?.(month);loadMonth();
    };
    host.querySelector('#grPersonPdf').onclick=async()=>{
      const [year,num]=month.split('-');
      try{await fetchProtectedFile('/api/reports/monthly/'+employeeId+'/pdf?year='+year+'&month='+Number(num),
        'dochadzka_'+person.personal_number+'_'+month+'.pdf');toast('PDF výkaz pripravený')}
      catch(e){toast(e.message,true)}
    };
    const numberCell=(r,key)=>{
      if(minutes(key))return groupReportHour(r[key],key==='saldo_min');
      if(key==='warnings')return Array.isArray(r[key])?(r[key].length?'⚠ '+esc(r[key].join('; ')):'✓'):esc(r[key]||'—');
      return esc(r[key]??'—');
    };
    function renderMonth(){
      if(!active())return;
      const summed=key=>dayRows.reduce((n,r)=>n+Number(r[key]||0),0);
      host.querySelector('#grPersonSummary').innerHTML=
        '<div><span>Odpracované</span><strong>'+groupReportHour(summed('worked_min'))+'</strong></div>'
        +'<div><span>Fond</span><strong>'+groupReportHour(summed('planned_min'))+'</strong></div>'
        +'<div><span>Saldo (orientačne)</span><strong>'+groupReportHour(summed('saldo_min'),true)+'</strong></div>';
      const selectionKey='bid-personal-month-columns-v1';
      const defaultKeys=['date','status','first_in','last_out','planned_min','worked_min','break_min',
        'credited_min','saldo_min','vacation_min','doctor_min','accompany_min','home_office_min',
        'business_trip_min','service_errand_min','sick_min','ocr_min','blood_donation_min','component','warnings'];
      let saved=null;
      try{saved=JSON.parse(localStorage.getItem(selectionKey)||'null')}catch{}
      const selectedKeys=Array.isArray(saved)?saved:defaultKeys;
      const fields=availableFields.filter(col=>col.key==='date'||selectedKeys.includes(col.key));
      const picker=host.querySelector('#grPersonalColumns');
      picker.innerHTML=availableFields.filter(x=>x.key!=='date').map(col=>
        '<label><input type="checkbox" data-person-col="'+esc(col.key)+'" '+(fields.some(x=>x.key===col.key)?'checked':'')+'> '+esc(col.label)+'</label>').join('')
        +'<button type="button" class="secondary mini" id="grPersonalColumnReset">Predvolené stĺpce</button>';
      picker.querySelectorAll('[data-person-col]').forEach(x=>x.onchange=()=>{
        const chosen=[...picker.querySelectorAll('[data-person-col]:checked')].map(y=>y.dataset.personCol);
        localStorage.setItem(selectionKey,JSON.stringify(chosen));renderMonth();
      });
      picker.querySelector('#grPersonalColumnReset').onclick=()=>{localStorage.removeItem(selectionKey);renderMonth()};
      host.querySelector('#grPersonalTable').innerHTML='<table class="gr-personal-grid"><thead><tr>'
        +fields.map(({key,label})=>'<th>'+esc(key==='date'?'Dátum':label)+'</th>').join('')+'<th>Pridať</th></tr></thead><tbody>'
        +dayRows.map(r=>'<tr class="'+(r.date===selectedDay?'gr-selected-day':'')+
            (settings.highlight_warnings!==false&&Array.isArray(r.warnings)&&r.warnings.length?' gr-warning-day':'')+'">'
          +fields.map(({key})=>'<td><button type="button" class="gr-personal-cell" data-person-day="'+esc(r.date)+'" data-person-field="'+key+'" title="Otvoriť a upraviť deň">'
            +(key==='date'?esc(r.date.slice(8)+'.'+r.date.slice(5,7)+'.'):numberCell(r,key))+'</button></td>').join('')
          +'<td><button type="button" class="secondary mini" data-person-day="'+esc(r.date)+'" data-person-field="add" aria-label="Pridať záznam '+esc(r.date)+'">＋</button></td></tr>').join('')
        +'</tbody></table>';
      host.querySelectorAll('[data-person-day]').forEach(btn=>btn.onclick=()=>{
        selectedDay=btn.dataset.personDay;focusedField=btn.dataset.personField;scrollRequested=true;
        renderMonth();loadDay();
      });
      host.__bidSelectDay=(day)=>{
        if(!day||!day.startsWith(month)||!dayRows.some(r=>r.date===day))return;
        selectedDay=day;focusedField='date';scrollRequested=true;renderMonth();loadDay();
      };
    }
    function renderDayEditor(){
      if(!active())return;
      const wrap=host.querySelector('#grPersonDayEditor');
      const selectedRow=dayRows.find(r=>r.date===selectedDay);
      const eventRows=activeEvents.filter(e=>localDay(e.at)===selectedDay);
      const wageRows=activeWages.filter(w=>w.day===selectedDay&&w.active);
      const absenceRows=activeAbsences.filter(a=>a.start<=selectedDay&&a.end>=selectedDay);
      const prefilled=defaultKind(focusedField);
      wrap.innerHTML='<div class="section-top"><div><h3>Dochádzka za '+esc(selectedDay)+'</h3><span class="muted">'
        +esc(selectedRow?.component||'Bez záznamu')+'</span></div></div>'
        +'<div class="gr-day-facts"><span>Príchod <strong>'+esc(selectedRow?.first_in||'—')+'</strong></span>'
        +'<span>Odchod <strong>'+esc(selectedRow?.last_out||'—')+'</strong></span>'
        +'<span>Odpracované <strong>'+groupReportHour(selectedRow?.worked_min||0)+'</strong></span>'
        +'<span>Prestávka <strong>'+groupReportHour(selectedRow?.break_min||0)+'</strong></span>'
        +'<span>Saldo <strong>'+groupReportHour(selectedRow?.saldo_min||0,true)+'</strong></span></div>'
        +'<div class="gr-editor-block"><h4>Príchody, odchody a prestávky</h4>'
        +(eventRows.length?'<div class="scroll"><table><thead><tr><th>Čas</th><th>Typ</th><th>Zdroj</th><th>Akcie</th></tr></thead><tbody>'
          +eventRows.map(e=>'<tr><td>'+esc(localClock(e.at).replace('T',' '))+'</td><td>'+esc(eventKinds[e.kind]||e.kind)+'</td><td>'+esc(e.origin||'—')+'</td><td>'
          +(e.kind==='void'?'Zneplatnené':'<button type="button" class="secondary mini" data-person-event-edit="'+e.id+'">Upraviť</button> <button type="button" class="secondary mini" data-person-event-void="'+e.id+'">Zneplatniť</button>')
          +' <button type="button" class="secondary mini" data-person-event-history="'+e.id+'">História</button></td></tr>').join('')
          +'</tbody></table></div>':'<p class="subtle">V tento deň nie sú záznamy príchodu alebo odchodu.</p>')
        +'<form id="grPersonPunchForm"><input type="hidden" name="event_id" value=""><div class="form-grid">'
        +'<label class="field"><span>Typ záznamu</span><select name="kind">'+options(eventKinds,eventKind(focusedField))+'</select></label>'
        +'<label class="field"><span>Dátum a čas</span><input type="datetime-local" name="occurred_at" value="'+esc(clockValue(selectedDay))+'" required></label>'
        +'<label class="field gr-reason"><span>Povinný dôvod (min. 8 znakov)</span><input name="reason" minlength="8" maxlength="400" required placeholder="Napr. zabudnutá karta, overené vedúcim"></label></div>'
        +'<div class="actions"><button type="submit" class="primary" id="grPunchSubmit">Uložiť záznam</button><button type="button" class="secondary" id="grPunchReset">Nový záznam</button></div></form></div>'
        +'<div class="gr-editor-block"><h4>Mzdové zložky a neprítomnosti</h4>'
        +(wageRows.length?'<div class="scroll"><table><thead><tr><th>Zložka</th><th>Rozsah</th><th>Poznámka</th><th>Akcia</th></tr></thead><tbody>'
          +wageRows.map(w=>'<tr><td>'+esc(payrollKinds[w.kind]||w.kind)+'</td><td>'+esc(w.mode==='all_day'?'Celý deň':w.mode==='punched'?'Podľa pípnutí':(w.starts_at?localClock(w.starts_at).slice(11):'')+' – '+(w.ends_at?localClock(w.ends_at).slice(11):''))+'</td><td>'+esc(w.note)+'</td><td><button type="button" class="secondary mini" data-person-wage-edit="'+w.id+'">Upraviť</button> <button type="button" class="secondary mini" data-person-wage-void="'+w.id+'">Stornovať</button></td></tr>').join('')
          +'</tbody></table></div>':'<p class="subtle">Bez ručne vložených mzdových zložiek v tento deň.</p>')
        +'<form id="grPersonWageForm"><input type="hidden" name="component_id" value=""><div class="form-grid">'
        +'<label class="field"><span>Mzdová zložka</span><select name="kind">'+options(payrollKinds,prefilled)+'</select></label>'
        +'<label class="field"><span>Rozsah</span><select name="mode"><option value="all_day">Celý pracovný deň</option><option value="time_range">Časový interval</option><option value="punched">Podľa pípnutí</option></select></label>'
        +'<label class="field gr-person-time hidden"><span>Od</span><input name="starts_at" type="time" value="08:00"></label>'
        +'<label class="field gr-person-time hidden"><span>Do</span><input name="ends_at" type="time" value="12:00"></label>'
        +'<label class="field gr-reason"><span>Pracovný dôvod / poznámka (min. 8 znakov)</span><input name="note" minlength="8" maxlength="400" required placeholder="Napr. vyšetrenie u lekára, schválené HR"></label>'
        +'</div><button type="submit" class="primary">＋ Pridať mzdovú zložku s auditom</button></form></div>'
        +'<div class="gr-editor-block"><h4>Dovolenky, PN, OČR a ostatné neprítomnosti</h4>'
        +(absenceRows.length?'<div class="scroll"><table><thead><tr><th>Typ</th><th>Od – do</th><th>Stav</th><th>Akcia</th></tr></thead><tbody>'
          +absenceRows.map(a=>'<tr><td>'+esc(absenceKinds[a.kind]||a.kind)+'</td><td>'+esc(a.start)+' – '+esc(a.end)+'</td><td>'
          +esc(a.status==='pending'?'Čaká na schválenie':a.status==='approved'?'Schválené':'Zamietnuté')+'</td><td>'
          +(a.status==='pending'?'<button type="button" class="secondary mini" data-person-absence-approve="'+a.id+'">Schváliť</button> <button type="button" class="secondary mini" data-person-absence-reject="'+a.id+'">Zamietnuť</button>':'—')
          +'</td></tr>').join('')+'</tbody></table></div>':'<p class="subtle">Žiadna evidencia neprítomnosti na vybraný deň.</p>')
        +'<form id="grPersonAbsenceForm"><div class="form-grid">'
        +'<label class="field"><span>Neprítomnosť</span><select name="kind">'+options(absenceKinds,absenceKinds[String(focusedField).replace(/_min$/,'')]?String(focusedField).replace(/_min$/,''):'vacation')+'</select></label>'
        +'<label class="field"><span>Od</span><input name="start" type="date" required value="'+esc(selectedDay)+'"></label>'
        +'<label class="field"><span>Do</span><input name="end" type="date" required value="'+esc(selectedDay)+'"></label>'
        +'<label class="field"><span>Minúty (nepovinné, iba 1 deň)</span><input name="minutes" type="number" min="1" max="1440" placeholder="Celodenné = prázdne"></label>'
        +'<label class="field gr-reason"><span>Poznámka</span><input name="note" maxlength="400" placeholder="Dôvod evidencie alebo podklad"></label>'
        +'</div><button type="submit" class="primary">＋ Pridať neprítomnosť</button></form>'
        +'<p class="subtle">Nová neprítomnosť spravidla čaká na schválenie. PN a OČR sú automaticky schválené podľa existujúcich pravidiel aplikácie.</p></div>'
        +'<p class="subtle">Opravy sa zaznamenávajú do auditu a rešpektujú uzavreté obdobia.</p>'
        +'<section class="gr-create-panel"><div class="section-top"><div><h4>Pridať alebo upraviť záznam</h4>'
        +'<p class="subtle">Uprav existujúci záznam tlačidlom Upraviť vyššie alebo pridaj nový.</p></div>'
        +'<button id="grAddRecord" class="primary" type="button">＋ Pridať</button></div>'
        +'<div id="grAddChoices" class="gr-add-choices hidden"><label class="field"><span>Čo chceš pridať?</span>'
        +'<select id="grAddRecordType"><option value="punch" '+(settings.default_add_type==="punch"?"selected":"")+'>Príchod, odchod alebo prestávka</option>'
        +'<option value="wage" '+(settings.default_add_type==="wage"?"selected":"")+'>Mzdová zložka</option>'
        +'<option value="absence" '+(settings.default_add_type==="absence"?"selected":"")+'>Dovolenka alebo neprítomnosť</option></select></label>'
        +'<button id="grAddContinue" class="secondary" type="button">Vybrať a pokračovať</button></div>'
        +'<div id="grFormHost" class="gr-form-host hidden"><div class="gr-form-heading">'
        +'<strong id="grActiveFormTitle"></strong><button type="button" id="grFormCancel" class="secondary mini">✕ Zrušiť</button></div></div></section>';
      setReasonFormInput(wrap.querySelector('#grPersonPunchForm [name="reason"]'),mandatory,'Dôvod opravy');
      setReasonFormInput(wrap.querySelector('#grPersonWageForm [name="note"]'),mandatory,'Pracovný dôvod / poznámka');
      const formHost=wrap.querySelector('#grFormHost');
      const forms={
        punch:wrap.querySelector('#grPersonPunchForm'),
        wage:wrap.querySelector('#grPersonWageForm'),
        absence:wrap.querySelector('#grPersonAbsenceForm')
      };
      for(const form of Object.values(forms)){
        form.classList.add('hidden');
        formHost.appendChild(form);
      }
      const showForm=(kind,title)=>{
        for(const [key,form] of Object.entries(forms)){
          form.classList.toggle('hidden',key!==kind);
        }
        wrap.querySelector('#grAddChoices').classList.add('hidden');
        formHost.classList.remove('hidden');
        wrap.querySelector('#grActiveFormTitle').textContent=title;
        formHost.scrollIntoView({behavior:'smooth',block:'nearest'});
      };
      const clearPunch=()=>{
        const form=forms.punch;
        form.reset();form.elements.event_id.value='';
        form.elements.kind.value=eventKind(focusedField);
        form.elements.occurred_at.value=selectedDay+(focusedField==='last_out'?'T16:00':'T08:00');
        wrap.querySelector('#grPunchSubmit').textContent='Pridať dochádzkový záznam';
      };
      const clearWage=()=>{
        const form=forms.wage;
        form.reset();form.elements.component_id.value='';
        form.querySelector('[name="kind"]').value=defaultKind(focusedField);
        form.querySelector('[name="mode"]').dispatchEvent(new Event('change'));
        form.querySelector('button[type="submit"]').textContent='Pridať mzdovú zložku';
      };
      const clearAbsence=()=>{forms.absence.reset();forms.absence.elements.start.value=selectedDay;forms.absence.elements.end.value=selectedDay;};
      wrap.querySelector('#grAddRecord').onclick=()=>{
        formHost.classList.add('hidden');
        const chooser=wrap.querySelector('#grAddChoices');
        chooser.classList.toggle('hidden');
        if(!chooser.classList.contains('hidden'))wrap.querySelector('#grAddRecordType').focus();
      };
      wrap.querySelector('#grAddContinue').onclick=()=>{
        const kind=wrap.querySelector('#grAddRecordType').value;
        if(kind==='punch'){clearPunch();showForm('punch','Nový príchod, odchod alebo prestávka')}
        else if(kind==='wage'){clearWage();showForm('wage','Nová mzdová zložka')}
        else{clearAbsence();showForm('absence','Nová neprítomnosť')}
      };
      wrap.querySelector('#grFormCancel').onclick=()=>{
        formHost.classList.add('hidden');
        wrap.querySelector('#grAddChoices').classList.add('hidden');
      };
      if(scrollRequested){
        scrollRequested=false;
        wrap.scrollIntoView({behavior:'smooth',block:'nearest'});
      }
      wrap.querySelector('#grPunchReset').onclick=()=>{clearPunch();showForm('punch','Nový dochádzkový záznam')};
      if(focusedField==='add'){
        wrap.querySelector('#grAddRecord').click();
      }
      wrap.querySelector('#grPersonWageForm [name=mode]').onchange=e=>wrap.querySelectorAll('.gr-person-time')
        .forEach(el=>el.classList.toggle('hidden',e.target.value!=='time_range'));
      wrap.querySelectorAll('[data-person-event-edit]').forEach(btn=>btn.onclick=()=>{
        const ev=eventRows.find(e=>e.id===Number(btn.dataset.personEventEdit));if(!ev)return;
        clearPunch();
        const form=forms.punch;
        form.elements.event_id.value=ev.id;form.elements.kind.value=ev.kind;
        form.elements.occurred_at.value=localClock(ev.at);
        wrap.querySelector('#grPunchSubmit').textContent='Uložiť opravený záznam';
        showForm('punch','Upraviť '+(eventKinds[ev.kind]||ev.kind));
        form.elements.occurred_at.focus();
      });
      wrap.querySelectorAll('[data-person-event-void]').forEach(btn=>btn.onclick=async()=>{
        if(!confirm('Naozaj zneplatniť tento dochádzkový záznam?'))return;
        const reason=auditReasonPrompt('zneplatnenia');
        if(reason===null)return;
        try{await api('/api/corrections/'+btn.dataset.personEventVoid+'/void',{method:'POST',body:JSON.stringify({reason})});
          dirty=true;toast('Záznam zneplatnený, audit uložený');await loadMonth();opts.onSaved?.()}
        catch(e){toast(e.message,true)}
      });
      wrap.querySelectorAll('[data-person-event-history]').forEach(btn=>btn.onclick=async()=>{
        try{const changes=await api('/api/corrections/history/'+btn.dataset.personEventHistory);
          alert(changes.map(x=>x.action+' · '+x.actor+' · '+(x.reason||'Bez poznámky')+' · '+String(x.at).slice(0,19)).join('\n')||'Bez histórie')}
        catch(e){toast(e.message,true)}
      });
      wrap.querySelectorAll('[data-person-wage-edit]').forEach(btn=>btn.onclick=()=>{
        const existing=wageRows.find(w=>w.id===Number(btn.dataset.personWageEdit));if(!existing)return;
        clearWage();
        const form=forms.wage;
        form.elements.component_id.value=existing.id;
        form.elements.kind.value=existing.kind;form.elements.mode.value=existing.mode;
        form.elements.note.value=existing.note||'';
        if(existing.starts_at)form.elements.starts_at.value=localClock(existing.starts_at).slice(11);
        if(existing.ends_at)form.elements.ends_at.value=localClock(existing.ends_at).slice(11);
        form.querySelector('[name="mode"]').dispatchEvent(new Event('change'));
        form.querySelector('button[type="submit"]').textContent='Uložiť opravu mzdovej zložky';
        showForm('wage','Upraviť mzdovú zložku');
        form.elements.kind.focus();
      });
      wrap.querySelectorAll('[data-person-wage-void]').forEach(btn=>btn.onclick=async()=>{
        if(!confirm('Stornovať mzdovú zložku?'))return;
        const reason=auditReasonPrompt('storna');
        if(reason===null)return;
        try{await api('/api/wage-components/'+btn.dataset.personWageVoid+'/cancel',{method:'POST',body:JSON.stringify({reason})});
          dirty=true;toast('Zložka auditovane stornovaná');await loadMonth();opts.onSaved?.()}
        catch(e){toast(e.message,true)}
      });
      for(const [action,route] of [['approve','approve'],['reject','reject']]){
        wrap.querySelectorAll('[data-person-absence-'+action+']').forEach(btn=>btn.onclick=async()=>{
          if(!confirm((action==='approve'?'Schváliť':'Zamietnuť')+' neprítomnosť zamestnanca?'))return;
          try{await api('/api/absences/'+btn.dataset['personAbsence'+action[0].toUpperCase()+action.slice(1)]+'/'+route,{method:'POST'});
            dirty=true;toast('Neprítomnosť bola '+(action==='approve'?'schválená':'zamietnutá'));await loadMonth();opts.onSaved?.()}
          catch(e){toast(e.message,true)}
        });
      }
      wrap.querySelector('#grPersonAbsenceForm').onsubmit=async e=>{
        e.preventDefault();
        const p=Object.fromEntries(new FormData(e.target));p.employee_id=employeeId;
        if(p.end<p.start)return toast('Koniec nesmie byť pred začiatkom',true);
        if(p.start!==p.end&&p.minutes)return toast('Minúty zadávaj iba pre jeden deň',true);
        p.minutes=p.minutes?Number(p.minutes):null;
        try{const response=await api('/api/absences',{method:'POST',body:JSON.stringify(p)});
          dirty=true;toast(response.status==='approved'?'Neprítomnosť zapísaná':'Neprítomnosť uložená – čaká na schválenie');await loadMonth();opts.onSaved?.()}
        catch(error){toast(error.message,true)}
      };
      wrap.querySelector('#grPersonPunchForm').onsubmit=async e=>{
        e.preventDefault();
        const form=e.target,record=Object.fromEntries(new FormData(form));
        const editId=record.event_id;delete record.event_id;
        const instant=new Date(record.occurred_at);
        if(!Number.isFinite(instant.getTime()))return toast('Neplatný dátum alebo čas',true);
        record.occurred_at=instant.toISOString();
        if(!editId)record.employee_id=employeeId;
        try{await api(editId?'/api/corrections/'+editId:'/api/corrections/manual',
          {method:'POST',body:JSON.stringify(record)});
          dirty=true;toast(editId?'Príchod / odchod upravený':'Záznam pridaný');await loadMonth();opts.onSaved?.()}
        catch(error){toast(error.message,true)}
      };
      wrap.querySelector('#grPersonWageForm').onsubmit=async e=>{
        e.preventDefault();
        const p=Object.fromEntries(new FormData(e.target));p.employee_id=employeeId;p.day=selectedDay;
        const editId=p.component_id;delete p.component_id;
        if(p.mode==='time_range'){
          const start=new Date(selectedDay+'T'+p.starts_at),end=new Date(selectedDay+'T'+p.ends_at);
          if(!(start<end))return toast('Koniec musí byť po začiatku',true);
          p.starts_at=start.toISOString();p.ends_at=end.toISOString();
        }else{p.starts_at=null;p.ends_at=null}
        try{await api(editId?'/api/wage-components/'+editId+'/replace':'/api/wage-components',
            {method:'POST',body:JSON.stringify(p)});
          dirty=true;toast(editId?'Mzdová zložka upravená':'Mzdová zložka doplnená');await loadMonth();opts.onSaved?.()}
        catch(error){toast(error.message,true)}
      };
    }
    async function loadDay(){
      if(!active())return;
      const seq=++sequence;
      host.querySelector('#grPersonDayEditor').innerHTML='<p class="subtle">Načítavam záznamy a mzdové zložky…</p>';
      try{
        const [events,wages,absences]=await Promise.all([
          api('/api/corrections/events?employee_id='+employeeId+'&start='+selectedDay+'&end='+selectedDay),
          api('/api/wage-components?year='+month.slice(0,4)+'&month='+Number(month.slice(5))+'&employee_id='+employeeId),
          api('/api/absences?year='+month.slice(0,4)+'&employee_id='+employeeId)
        ]);
        if(seq!==sequence||!active())return;
        activeEvents=events;activeWages=wages;activeAbsences=absences;renderDayEditor();
      }catch(e){if(seq===sequence&&active()){host.querySelector('#grPersonDayEditor').innerHTML='<p class="error">'+esc(e.message)+'</p>';toast(e.message,true)}}
    }
    async function loadMonth(){
      if(!active())return;
      const seq=++sequence;
      host.querySelector('#grPersonalTable').innerHTML='<p class="subtle">Načítavam osobnú dochádzku…</p>';
      try{
        const response=await api('/api/group-report?mode=employee&year='+month.slice(0,4)+'&month='+Number(month.slice(5))+'&employee_id='+employeeId);
        if(seq!==sequence||!active())return;
        dayRows=response.rows||[];
        const omitted=new Set(['personal_number','name','department','job_title']);
        availableFields=(response.columns||[]).filter(col=>!omitted.has(col.key));
        renderMonth();
        loadDay();
      }catch(e){if(seq===sequence&&active()){host.querySelector('#grPersonalTable').innerHTML='<p class="error">'+esc(e.message)+'</p>';toast(e.message,true)}}
    }
    await loadMonth();
    if(active())sheet.focus?.();
  };
})();
