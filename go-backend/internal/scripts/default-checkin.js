(async () => {
  if (location.origin !== new URL(checkinContext.site.domain).origin) { console.error('请在配置的原站页面执行脚本'); return; }
  const A = checkinContext.accounts.map(a => ({n: a.name, t: a.management_pat, u: a.user_id}));
  const SITEKEY = checkinContext.turnstile.site_key;
  if (!SITEKEY) { console.error('未拿到 sitekey，请回 Web UI 重新点一次签到'); return; }
  if (!window.turnstile) {
    await new Promise((res, rej) => { const s = document.createElement('script');
      s.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js'; s.onload = res; s.onerror = rej;
      document.head.appendChild(s); });
    await new Promise(r => setTimeout(r, 1500));
  }
  let box = document.getElementById('__ts_box');
  if (!box) { box = document.createElement('div'); box.id = '__ts_box';
    box.style.cssText = 'position:fixed;right:12px;bottom:12px;z-index:99999;background:#fff;padding:8px;border-radius:8px;box-shadow:0 2px 12px rgba(0,0,0,.3)';
    document.body.appendChild(box); }
  let wid = null, seq = 0, pend = null;
  const settle = (s, err, tok) => { if (s !== seq || !pend) return; const p = pend; pend = null;
    err ? p.rej(new Error(err)) : p.res(tok); };
  const getToken = () => { const s = ++seq; return new Promise((res, rej) => { pend = { res, rej };
    if (wid !== null) { try { turnstile.remove(wid); } catch (e) {} wid = null; }
    wid = turnstile.render(box, { sitekey: SITEKEY,
      callback: t => settle(s, null, t),
      'error-callback': e => settle(s, 'Turnstile 错误 ' + e),
      'timeout-callback': () => settle(s, 'Turnstile 超时') });
    setTimeout(() => settle(s, 'Turnstile 30s 超时'), 30000); }); };
  let ok = 0, already = 0, bad = 0;
  console.log('%c开始签到 ' + A.length + ' 个账号', 'color:#f59e0b;font-weight:bold');
  for (let i = 0; i < A.length; i++) {
    const a = A[i];
    try {
      const tok = await getToken();
      const r = await fetch(checkinContext.site.sign_in_path + '?turnstile=' + encodeURIComponent(tok), { method: 'POST',
        credentials: 'omit',
        headers: { Authorization: 'Bearer ' + a.t, [checkinContext.site.api_user_key]: a.u, Accept: 'application/json' } });
      const d = await r.json();
      if (r.ok && d.success === true) { ok++; console.log('[' + (i+1) + '/' + A.length + '] ✓ ' + a.n + ' 签到成功'); }
      else if (r.ok && d.success === false && d.message === '今日已签到') { already++; console.log('[' + (i+1) + '/' + A.length + '] = ' + a.n + ' 今日已签到'); }
      else { bad++; console.warn('[' + (i+1) + '/' + A.length + '] ✗ ' + a.n + ' ' + d.message); }
    } catch (e) { bad++; console.error('[' + (i+1) + '/' + A.length + '] ✗ ' + a.n + ' ' + e.message); }
  }
  try { turnstile.remove(wid); } catch (e) {}
  box.remove();
  console.log('%c完成：新签 ' + ok + ' · 已签 ' + already + ' · 失败 ' + bad + '，回 Web UI 点「同步状态」',
    'color:#10b981;font-weight:bold');
})();
