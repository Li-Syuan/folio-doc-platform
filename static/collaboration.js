(() => {
  const root = document.querySelector('.collaboration'); if (!root) return;
  const base = `/documents/${root.dataset.document}/office/`;
  const notice = document.getElementById('office-notice');
  let pending = false, dirty = false, baseline = null, started = 0, previousSaved = null;
  const csrf = document.querySelector('#office-csrf input').value;
  async function send(action, fields = {}) {
    const r = await fetch(base + action + '/', {method:'POST', headers:{'X-CSRFToken':csrf}, body:new URLSearchParams(fields)});
    let data; try { data = await r.json(); } catch { throw new Error('連線或登入已失效，請重新登入。'); }
    if (!r.ok) throw new Error(data.error || '操作失敗'); return data;
  }
  document.addEventListener('office-dirty', e => { dirty = !!e.detail; });
  async function refresh() {
    try {
      const r = await fetch(base+'status/', {cache:'no-store'}); if (!r.ok) throw new Error();
      const data = await r.json();
      if (pending && data.saved_at && data.saved_at !== baseline) { pending=false; notice.textContent='平台已收到儲存檔案。'; }
      if (pending && Date.now()-started>60000) { pending=false; notice.textContent='尚未確認回存，請保留編輯器並重試。'; }
      previousSaved=data.saved_at;
      document.getElementById('saved-version').textContent=`已存入平台：v${data.revision}`+(data.saved_at?' · '+new Date(data.saved_at).toLocaleTimeString():'');
      document.getElementById('save-state').textContent=data.error || (pending?'等待平台回存…':dirty?'編輯器有變更，尚待回存':data.busy?'共編工作階段進行中':'共編已結束');
      const list=document.getElementById('collaborators'); list.replaceChildren();
      if (!data.users.length) list.textContent=data.busy?'等待 Office 更新連線名單…':'目前沒有編輯中的成員';
      for (const user of data.users) {
        const row=document.createElement('p');row.append(document.createTextNode('● '+user.username+' '));
        if(data.can_manage){const b=document.createElement('button');b.className='button';b.textContent='中斷編輯';b.onclick=async()=>{
          if(!confirm(`中斷 ${user.username} 在此文件的所有現有編輯連線？會先要求儲存，但尚未傳到伺服器的修改可能遺失。`))return;
          b.disabled=true;try{const d=await send('drop',{user:user.id});notice.textContent=d.message;baseline=previousSaved;pending=true;started=Date.now();}catch(e){notice.textContent=e.message;}finally{b.disabled=false;}
        };row.append(b);}list.append(row);
      }
    } catch { document.getElementById('save-state').textContent='無法更新連線狀態，請確認登入與服務。'; }
  }
  const save=document.getElementById('request-save');if(save)save.onclick=async()=>{
    save.disabled=true;baseline=previousSaved;pending=true;started=Date.now();
    try{const d=await send('save');if(d.unchanged){pending=false;notice.textContent='Office 沒有新的可儲存變更；平台版本如上。';}else notice.textContent='儲存指令已送出，等待平台確認。';}catch(e){pending=false;notice.textContent=e.message;}finally{save.disabled=false;}
  };
  refresh();setInterval(refresh,5000);
})();
