(() => {
  const form = document.getElementById('draft-form'); if (!form) return;
  const text = form.elements.text, status = document.getElementById('draft-status');
  const publish = document.getElementById('publish-draft');
  let saved = text.value, timer, flight = null;
  async function save() {
    if (flight) { await flight; return save(); }
    if (text.value === saved) return;
    const value = text.value;
    status.textContent = '正在暫存…';
    flight = (async () => {
      const response = await fetch(document.getElementById('draft-editor').dataset.save, {
        method:'POST', headers:{'X-CSRFToken':form.elements.csrfmiddlewaretoken.value},
        body: new URLSearchParams({text:value,revision:form.elements.revision.value})
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || '暫存失敗');
      saved = value;
      for (const field of document.querySelectorAll('input[name="revision"]')) field.value = data.revision;
      status.textContent = '已暫存 · ' + new Date(data.saved_at).toLocaleTimeString();
    })();
    try { await flight; } finally { flight = null; }
  }
  function failed(e) { status.textContent = '尚未儲存：' + e.message + '。請保留此頁或複製內容。'; }
  text.addEventListener('input', () => {clearTimeout(timer); status.textContent='有尚未暫存的修改';timer=setTimeout(()=>save().catch(failed),1000);});
  form.addEventListener('submit', e => {e.preventDefault();save().catch(failed);});
  publish.addEventListener('submit', async e => {e.preventDefault();clearTimeout(timer);try {await save();if(text.value !== saved) await save();publish.submit();} catch(error){failed(error);}});
  window.addEventListener('beforeunload', e => {if(text.value !== saved){e.preventDefault();e.returnValue='';}});
})();
