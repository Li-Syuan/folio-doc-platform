// Runs inside the Office iframe so editing activity is visible across origins.
// This banner never extends a session; ONLYOFFICE enforces disconnection.
(() => {
  if (new URLSearchParams(location.search).get('mode') === 'view') return;
  const tag = document.currentScript;
  const idle = Number(tag.dataset.idleSeconds) * 1000;
  const warning = Number(tag.dataset.warningSeconds) * 1000;
  let lastActivity = Date.now();
  const banner = document.createElement('div');
  banner.id = 'folio-idle-warning';
  banner.setAttribute('role', 'alert');
  banner.style.cssText = 'display:none;position:fixed;top:44px;left:20%;right:20%;z-index:2147483647;background:#fff0c2;color:#513900;padding:14px;border:2px solid #a97500;border-radius:8px;font:15px sans-serif;text-align:center;pointer-events:none';
  document.body.append(banner);
  function activity(event) {
    if (!event.isTrusted) return;
    lastActivity = Date.now();
    banner.style.display = 'none';
  }
  for (const name of ['keydown', 'pointerdown', 'pointermove', 'wheel', 'touchstart']) {
    document.addEventListener(name, activity, {capture:true, passive:true});
  }
  setInterval(() => {
    const remaining = idle - (Date.now() - lastActivity);
    banner.style.display = remaining <= warning ? 'block' : 'none';
    banner.textContent = remaining > 0
      ? `閒置提醒：預計 ${Math.ceil(remaining / 1000)} 秒後中斷編輯。請在編輯器內操作以繼續。`
      : '已達閒置期限，編輯連線即將中斷；重新開啟文件即可繼續。';
  }, 1000);
})();
