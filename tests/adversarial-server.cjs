// Isolated browser fault server. Never contacts a real upstream or production data.
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const dist = path.resolve(process.argv[2] || path.join(__dirname,'../frontend/dist'));
const output = path.resolve(process.argv[3] || path.join(require('node:os').tmpdir(),'api-manager-adversarial'));
fs.mkdirSync(output,{recursive:true});
const state={};
const save=()=>fs.writeFileSync(path.join(output,'browser-state.json'),JSON.stringify(state,null,2));
const sites=[{id:'a',label:'Alpha',domain:'https://alpha.invalid',system:'newapi',disabled:false},{id:'b',label:'Beta',domain:'https://beta.invalid',system:'newapi',disabled:false},{id:'off',label:'Disabled',domain:'https://disabled.invalid',system:'newapi',disabled:true}].map(s=>({...s,tier:'paid',use_proxy:false,concurrency:1,quota_per_unit:500000,checkin_provider:'none'}));
const accounts={a:[{name:'A-one',auth:'token',user_id:'1',access_token:'fixture-a'},{name:'A-two',auth:'token',user_id:'2',access_token:'fixture-a2'}],b:[{name:'B-one',auth:'token',user_id:'3',access_token:'fixture-b'}],off:[{name:'Off',auth:'token',user_id:'4',access_token:'fixture-off'}]};
for(const scenario of ['mixed','all-failed','bad-json','auth-outage','auth-expiry','live-expiry','bad-list','chunk-once','chunk-always','old-release']){
 const stats=state[scenario]={requests:[],documents:[],chunks:0,logins:0,checks:0};
 const server=http.createServer(async(req,res)=>{
  const url=new URL(req.url,'http://localhost');
  let raw='';for await(const chunk of req)raw+=chunk;
  let body;try{body=raw?JSON.parse(raw):null}catch{body=null}
  stats.requests.push({method:req.method,path:url.pathname,...(url.pathname.endsWith('/query')?{body}: {})});save();
  const json=(data,status=200)=>{res.writeHead(status,{'Content-Type':'application/json','Cache-Control':'no-store'});res.end(JSON.stringify(data));};
  if(url.pathname.startsWith('/api/')){
   if(url.pathname==='/api/login'){stats.logins++;save();return json({success:true,token:'fixture-session'});}
   if(url.pathname==='/api/check-auth'){
    stats.checks++;save();
    if(scenario==='auth-outage'&&stats.checks===1)return json({error:'fixture outage'},503);
    if(scenario==='auth-expiry'&&stats.logins===1)return json({authenticated:false});
    return json({authenticated:true});
   }
   if(url.pathname==='/api/sites'){
    if(scenario==='bad-list')return json({success:true,sites:[null]});
    if(scenario==='bad-json'&&req.method==='POST'){res.writeHead(200,{'Content-Type':'text/html'});return res.end('<html>gateway failed</html>');}
    return json({success:true,sites});
   }
   if(url.pathname==='/api/sites/health')return json({success:true,health:{}});
   if(url.pathname==='/api/config')return json({success:true,data:{accounts:[]}});
   if(url.pathname==='/api/usage/today')return json({success:true,baseline:{'a:A-one':0,'a:A-two':0,'b:B-one':0}});
   const match=/^\/api\/site\/([^/]+)\/(accounts|query|turnstile)$/.exec(url.pathname);
   if(match){
    const [,id,action]=match;
    if(action==='accounts')return json({success:true,accounts:accounts[id]||[]});
    if(action==='turnstile')return json({success:true,turnstile_check:false,checkin_enabled:false});
    if(action==='query')return setTimeout(()=>{
     if(scenario==='live-expiry'&&stats.logins===1)return json({error:'session expired'},401);
     if(scenario==='all-failed'||id==='b')return json({success:false,error:'模拟上游 503'},503);
     const selected=(accounts[id]||[]).filter(a=>!body?.names||body.names.includes(a.name));
     return json({success:true,results:selected.map(a=>({name:a.name,success:true,quota:a.name==='A-one'?0:12,used:0,username:a.name}))});
    },450);
   }
   return json({success:true,accounts:[],status:{accounts:{},running:false},settings:{},providers:[]});
  }
  if(/^\/assets\/accounts-page-.*\.js$/.test(url.pathname)){
   stats.chunks++;save();
   if(scenario==='chunk-always'||scenario==='chunk-once'&&stats.chunks===1){res.writeHead(404,{'Cache-Control':'no-store'});return res.end('retired chunk');}
  }
  let file=path.join(dist,url.pathname.replace(/^\//,''));
  if(!file.startsWith(dist+path.sep)){res.writeHead(400);return res.end();}
  if(!url.pathname.startsWith('/assets/')){
   if(url.pathname==='/favicon.ico'){res.writeHead(404);return res.end();}
   stats.documents.push(url.pathname+url.search);save();file=path.join(dist,'index.html');
   if(scenario==='old-release'){
    const old=fs.readFileSync(path.join(output,'old-index.html'),'utf8');res.writeHead(200,{'Content-Type':'text/html','Cache-Control':'no-store'});return res.end(old);
   }
  }
  if(!fs.existsSync(file)){res.writeHead(404);return res.end('not found');}
  res.writeHead(200,{'Content-Type':{'.html':'text/html; charset=utf-8','.js':'text/javascript; charset=utf-8','.css':'text/css; charset=utf-8'}[path.extname(file)]||'application/octet-stream','Cache-Control':'no-store'});fs.createReadStream(file).pipe(res);
 });
 server.listen(0,'127.0.0.1',()=>{stats.url='http://127.0.0.1:'+server.address().port;save();console.log(scenario+': '+stats.url);});
}
