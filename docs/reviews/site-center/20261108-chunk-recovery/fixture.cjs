const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const dist = path.resolve('C:/Users/ytz/.codex/worktrees/go-management-backend/newapi-checkin-anx/frontend/dist');
const output = __dirname;
const states = {};
function save() { fs.writeFileSync(path.join(output, 'state.json'), JSON.stringify(states, null, 2)); }
for (const scenario of ['once', 'always']) {
  const state = states[scenario] = { documents: [], chunkRequests: 0, failures: 0 };
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://localhost');
    const json = (value, status = 200) => { res.writeHead(status, {'Content-Type':'application/json','Cache-Control':'no-store'}); res.end(JSON.stringify(value)); };
    if (url.pathname.startsWith('/api/')) {
      if (req.method !== 'GET' && url.pathname !== '/api/login') return json({success:false}, 405);
      if (url.pathname === '/api/login') return json({success:true,token:'fixture-session-only'});
      if (url.pathname === '/api/check-auth') return json({authenticated:true});
      if (url.pathname === '/api/sites') return json({success:true,sites:[]});
      if (url.pathname === '/api/sites/health') return json({success:true,health:{}});
      if (url.pathname === '/api/config') return json({success:true,data:{accounts:[]}});
      if (url.pathname === '/api/usage/today') return json({success:true,baseline:{}});
      return json({success:true,accounts:[]});
    }
    if (/^\/assets\/accounts-page-.*\.js$/.test(url.pathname)) {
      state.chunkRequests++;
      if (scenario === 'always' || state.failures === 0) {
        state.failures++; save(); res.writeHead(404, {'Content-Type':'text/plain','Cache-Control':'no-store'}); return res.end('retired chunk');
      }
    }
    let filename = path.join(dist, url.pathname.replace(/^\//,''));
    if (!filename.startsWith(dist + path.sep) && filename !== dist) { res.writeHead(400); return res.end(); }
    if (!url.pathname.startsWith('/assets/')) {
      filename = path.join(dist, 'index.html');
      state.documents.push(url.pathname + url.search + url.hash);
    }
    save();
    if (!fs.existsSync(filename)) { res.writeHead(404); return res.end('not found'); }
    const mime = {'.html':'text/html; charset=utf-8','.js':'text/javascript; charset=utf-8','.css':'text/css; charset=utf-8'};
    res.writeHead(200, {'Content-Type':mime[path.extname(filename)] || 'application/octet-stream','Cache-Control':'no-store'});
    fs.createReadStream(filename).pipe(res);
  });
  server.listen(0, '127.0.0.1', () => { state.url = 'http://127.0.0.1:' + server.address().port; save(); console.log(scenario + ': ' + state.url); });
}
