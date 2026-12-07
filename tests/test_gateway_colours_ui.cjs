'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const css=fs.readFileSync(path.join(__dirname,'../dashboard/static/style.css'),'utf8');
const source=fs.readFileSync(path.join(__dirname,'../dashboard/static/app.js'),'utf8');
const A='owner@example.test',B='alternate@example.test';

// Each gateway has its own colour in both themes; status colours are not reused for accounts.
assert.match(css,/:root\{[^}]*--codex:#[0-9a-f]{6};--codex-2:#[0-9a-f]{6};--claude:#[0-9a-f]{6};--claude-2:#[0-9a-f]{6}/);
assert.match(css,/\[data-theme=light\]\{[^}]*--codex:#[0-9a-f]{6};--codex-2:#[0-9a-f]{6};--claude:#[0-9a-f]{6};--claude-2:#[0-9a-f]{6}/);
assert.doesNotMatch(css,/\.mint\{background/);
for(const rule of ['tbody tr.codex-row,tbody tr.claude-row{background:var(--surface)'])assert.ok(css.includes(rule),rule);
// Cards and table rows of a gateway share one palette in both themes, so they cannot drift apart.
// Codex's accent is its ink: grey text and controls in dark theme, the black itself in light.
for(const [g,accent] of [['codex','codex-ink'],['claude','claude']]){
  assert.ok(css.includes(`.account-card.${g}-card,tbody tr.${g}-row{--accent:var(--${accent})`),g);
  assert.ok(css.includes(`[data-theme=light] .account-card.${g}-card,[data-theme=light] tbody tr.${g}-row{--surface:`),g);
}

// Provider accents follow Artificial Analysis's creator colours: light theme uses them as is where they read on white
// (Gemini one step darker so it reads on its tinted card, Kimi deeper so it stays apart from Meta), dark theme lifts them.
{
  const tokens=theme=>{
    const out={};
    const blocks=[...css.matchAll(/(?:^|[}\s]):root\{([^}]*)\}/g)].map(m=>m[1]);
    if(theme==='light')blocks.push(...[...css.matchAll(/(?:^|[}\s])\[data-theme=light\]\{([^}]*)\}/g)].map(m=>m[1]));
    for(const b of blocks)for(const [,k,v] of b.matchAll(/--([\w-]+):(#[0-9a-f]{6}\b|#[0-9a-f]{3}\b|var\(--[\w-]+\)(?=;|$))/g))out[k]=v;
    // A token set to another one (light theme's Codex inks) takes its value.
    for(const k in out)for(let i=0;i<4&&out[k].startsWith('var(');i++)out[k]=out[/var\(--([\w-]+)\)/.exec(out[k])[1]];
    return out;
  };
  const hex=h=>{h=h.slice(1);if(h.length===3)h=[...h].map(c=>c+c).join('');return [0,2,4].map(i=>parseInt(h.slice(i,i+2),16)/255);};
  const lin=c=>c<=.04045?c/12.92:((c+.055)/1.055)**2.4;
  const lum=h=>{const [r,g,b]=hex(h).map(lin);return .2126*r+.7152*g+.0722*b;};
  const contrast=(a,b)=>{const x=lum(a),y=lum(b);return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);};
  const oklab=h=>{const [r,g,b]=hex(h).map(lin);
    const l=Math.cbrt(.4122214708*r+.5363325363*g+.0514459929*b),m=Math.cbrt(.2119034982*r+.6806995451*g+.1073969566*b),s=Math.cbrt(.0883024619*r+.2817188376*g+.6299787005*b);
    return [.2104542553*l+.793617785*m-.0040720468*s,1.9779984951*l-2.428592205*m+.4505937099*s,.0259040371*l+.7827717662*m-.808675766*s];};
  // Perceptual distance (OKLab, x100): about 10 is clearly different side by side.
  const distance=(a,b)=>{const x=oklab(a),y=oklab(b);return 100*Math.hypot(x[0]-y[0],x[1]-y[1],x[2]-y[2]);};
  const hueOf=h=>{const [,a,b]=oklab(h);return (Math.atan2(b,a)*180/Math.PI+360)%360;};
  const mixHex=(a,p,b)=>'#'+hex(a).map((v,i)=>Math.round((v*p+hex(b)[i]*(1-p))*255).toString(16).padStart(2,'0')).join('');
  const dark=tokens('dark'),light=tokens('light');
  for(const [name,value] of Object.entries({codex:'#1f1f1f',claude:'#cc785c',xai:'#736cd3',meta:'#0089f4'}))assert.equal(light[name],value,name);
  assert.equal(dark.kimi,'#047afe');
  // Antigravity is Google's, so it shares Gemini's green.
  for(const t of [dark,light])for(const k of ['','-2'])assert.equal(t['antigravity'+k],t['gemini'+k],'antigravity'+k);
  // Card surfaces: Codex, Claude and xAI set theirs; the others tint a fixed base with their accent.
  const own=(theme,g)=>{
    const sel=theme==='light' ? `[data-theme=light] .account-card.${g}-card,[data-theme=light] tbody tr.${g}-row{` : `.account-card.${g}-card,tbody tr.${g}-row{`;
    const at=css.indexOf(sel);return at<0 ? null : /--surface:(#[0-9a-f]{6})/.exec(css.slice(at,css.indexOf('}',at)))?.[1];
  };
  const tint=/\{--surface:color-mix\(in srgb,var\(--accent\) ([\d.]+)%,(#[0-9a-f]{3,6})\)/g, [darkTint,lightTint]=[...css.matchAll(tint)].map(m=>[+m[1]/100,m[2]]);
  assert.ok(darkTint&&lightTint,'generic card tints');
  for(const [theme,t,page,generic] of [['dark',dark,dark.surface,darkTint],['light',light,light.surface,lightTint]]){
    // What reads of a colour: its ink where it has one (dark Codex), else the colour itself.
    const seen=k=>t[`${k}-ink`] || t[k];
    for(const g of ['codex','claude','xai','gemini','meta','kimi','antigravity','devin','compat']){
      const card=own(theme,g) || mixHex(t[g],generic[0],generic[1]);
      // Quota figures sit on the card and chart marks on the page: both need 3:1.
      assert.ok(contrast(seen(g),card)>=3,`${theme} ${g} ${seen(g)} on card ${card}: ${contrast(seen(g),card).toFixed(2)}`);
      assert.ok(contrast(seen(g),page)>=3,`${theme} ${g} ${seen(g)} on page: ${contrast(seen(g),page).toFixed(2)}`);
      assert.ok(contrast(t[`${g}-2`] ? seen(`${g}-2`) : seen(g),page)>=3,`${theme} ${g}-2 on page`);
    }
    // Codex is OpenAI's black in both themes. Its four shades stay apart from each other and from the page's muted and
    // faint greys, which axes, the crosshair and "Other models" use.
    const codex=['codex','codex-2','codex-3','codex-4'];
    if(theme==='light')codex.map(k=>t[k]).forEach((a,i,all)=>{
      for(const b of all.slice(i+1))assert.ok(distance(a,b)>=9,`light codex shades ${a} ${b}: ${distance(a,b).toFixed(1)}`);
      for(const k of ['muted','faint'])assert.ok(distance(a,t[k])>=7,`light ${a} vs ${k}: ${distance(a,t[k]).toFixed(1)}`);
    });
    // In dark theme the shades are dark fills ringed in a grey ink, which is also their line and text colour; nothing
    // reads as white. Each ink is a model's line, so it needs 3:1 on the page and stays apart from the other inks and
    // from muted. Dark faint sits at the 3:1 lightness and, without white, only three inks fit above it, so the dimmest
    // sits just under it: neutral against faint's blue, about 6 away.
    else codex.forEach((k,i)=>{
      const fill=t[k],ink=t[`${k}-ink`];
      assert.ok(oklab(fill)[0]<=.36,`dark ${k} fill ${fill} is dark: L ${oklab(fill)[0].toFixed(2)}`);
      assert.ok(distance(fill,t.faint)>=15,`dark ${k} fill ${fill} apart from faint`);
      assert.ok(ink && oklab(ink)[0]<=.86,`dark ${k}-ink ${ink} is grey, not white`);
      assert.ok(contrast(ink,page)>=3,`dark ${k}-ink ${ink} on page: ${contrast(ink,page).toFixed(2)}`);
      assert.ok(contrast(ink,fill)>=2,`dark ${k}-ink ${ink} shows on its fill ${fill}`);
      for(const j of codex.slice(i+1))assert.ok(distance(ink,t[`${j}-ink`])>=9,`dark codex inks ${ink} ${t[`${j}-ink`]}: ${distance(ink,t[`${j}-ink`]).toFixed(1)}`);
      assert.ok(distance(ink,t.muted)>=7,`dark ${ink} vs muted: ${distance(ink,t.muted).toFixed(1)}`);
      assert.ok(distance(ink,t.faint)>=6,`dark ${ink} vs faint: ${distance(ink,t.faint).toFixed(1)}`);
    });
    // Claude's fourth shade is a clay in Anthropic's terracotta hue (#cc785c sits at 39°), never gold or yellow, and
    // clearly apart from the other three.
    const c4=t['claude-4'];
    assert.ok(hueOf(c4)>=25 && hueOf(c4)<=55,`${theme} claude-4 ${c4} hue ${hueOf(c4).toFixed(0)}° is terracotta, not yellow`);
    for(const k of ['claude','claude-2','claude-3'])assert.ok(distance(c4,t[k])>=9,`${theme} claude-4 vs ${k}: ${distance(c4,t[k]).toFixed(1)}`);
    assert.ok(contrast(c4,page)>=3,`${theme} claude-4 on page: ${contrast(c4,page).toFixed(2)}`);
    assert.ok(distance(t.codex,t.xai)>=25,`${theme} Codex and xAI apart`);
    assert.ok(distance(t.meta,t.kimi)>=12,`${theme} Meta and Kimi apart: ${distance(t.meta,t.kimi).toFixed(1)}`);
  }
}
// Dark Codex marks are matched on the var(--codex…) the renderers write (seriesColor below): each shade finds its ink,
// filled shapes take an ink outline, lines the ink and inline backgrounds an inset ink ring. Card allowance bars are black
// with the ink ring. All of it is scoped to dark theme.
for(const n of ['','-2','-3','-4'])assert.ok(css.includes(`[data-theme=dark] :is([fill="var(--codex${n})"],[stroke="var(--codex${n})"],[style*="var(--codex${n})"],[fill="var(--codex${n})"]+.sep){--mark-ink:var(--codex${n}-ink)}`),'codex'+n);
for(const rule of ['[data-theme=dark] [fill^="var(--codex"],[data-theme=dark] [fill^="var(--codex"]+.sep{stroke:var(--mark-ink);stroke-width:1px}',
  '[data-theme=dark] path[fill=none][stroke^="var(--codex"]{stroke:var(--mark-ink)}','[data-theme=dark] [style*="var(--codex"]{box-shadow:inset 0 0 0 1px var(--mark-ink)}',
  '[data-theme=dark] .codex-card:not(.is-off,.is-out) .quota-track>span:not(.pace-bar),'])assert.ok(css.includes(rule),rule);
assert.doesNotMatch(css,/(?:^|\})\s*:?[\w:(]*\[(?:fill|stroke|style)[^\]]*var\(--codex/m,'Codex mark rules are scoped to dark theme');

const elements=new Map();
function element(id){
  return {id,hidden:false,disabled:false,value:'',textContent:'',innerHTML:'',className:'',title:'',checked:false,style:{},
    options:[],addEventListener(){},removeAttribute(){},focus(){},querySelector(){return null;},before(){},classList:{toggle(){}}};
}
const storage=new Map();
const document={documentElement:{dataset:{}},body:{},querySelectorAll:()=>[],querySelector:()=>null,activeElement:null,
  getElementById(id){if(!elements.has(id))elements.set(id,element(id));return elements.get(id);}};
const $=id=>document.getElementById(id);
const context=vm.createContext({document,Date,JSON,Math,
  localStorage:{getItem:k=>storage.has(k)?storage.get(k):null,setItem:(k,v)=>storage.set(k,v)}});
vm.runInContext(source.slice(0,source.indexOf("window.addEventListener('hashchange'")),context);

const now=Date.now()/1000;
const window=(kind,label,used,offset)=>({kind,label,used,remaining:100-used,resets_at:now+offset,seconds:kind==='five_hour'?18000:604800});
function snapshot(){
  return {read_only:false,health:{},
    gateway:{online:true,accounts:[{id:'a1',label:A,email:A},{id:'a2',label:B,email:B}],
      claude_accounts:[{auth_index:'c0',email:A},{auth_index:'c1',email:B}]},
    watch_accounts:[
      {id:'claude',email:A,status:'ok',checked_at:new Date().toISOString(),routing_id:'c'.repeat(64),routing_enabled:true,runtime_available:true,
        windows:[window('five_hour','5-hour limit',20,9000),window('seven_day','Weekly · all models',97,200000)]},
      {id:'claude-b',independent_windows:true,email:B,status:'ok',checked_at:new Date().toISOString(),routing_id:'d'.repeat(64),routing_enabled:true,runtime_available:true,
        windows:[window('five_hour','5-hour limit',12,14000),window('seven_day','Weekly · all models',2,480000)]}]};
}
// Values from the page's realm compare by content.
const set=data=>{context.fixture=data;vm.runInContext('current=fixture;failed=false',context);};

// Series and palette are tied to account identity and survive reordered inventories.
set(snapshot());
assert.equal(context.series('codex','a1'),'codex:a1');
assert.equal(context.series('codex','a2'),'codex:a2');
assert.equal(context.series('claude','c0'),'claude:claude');
assert.equal(context.series('claude','c1'),'claude:claude-b');
assert.equal(Object.fromEntries([...context.seriesEntries()].map(([k,v])=>[k,v.name]))['codex:a1'],A);
assert.equal(Object.fromEntries([...context.seriesEntries()].map(([k,v])=>[k,v.name]))['codex:a2'],B);
context.fixture.gateway.accounts=[{id:'custom-a',key:'z.json',email:'z@example.test'},{id:'custom-b',key:'a.json',email:'a@example.test'}];
const key=context.series('codex','custom-a'),color=context.seriesColor(key);
context.fixture.gateway.accounts.reverse();
assert.equal(context.series('codex','custom-a'),key);
assert.equal(context.seriesColor(key),color);
assert.equal(Object.fromEntries([...context.seriesEntries()].map(([k,v])=>[k,v.name]))['codex:z.json'],'z@example.test');
assert.equal(context.series('codex','missing'),'codex:removed:missing');
// Accounts sharing a colour family take its four shades in a fixed order: the family's own provider first, then by
// provider and key, with removed history last. Order survives reordered inventories; a provider total takes the first.
set(snapshot());
const shades=()=>['codex:a1','codex:a2','claude:claude','claude:claude-b','codex:total'].map(k=>context.seriesColor(k)).join();
assert.equal(shades(),'var(--codex),var(--codex-2),var(--claude),var(--claude-2),var(--codex)');
context.fixture.gateway.accounts.reverse();context.fixture.watch_accounts.reverse();
assert.equal(shades(),'var(--codex),var(--codex-2),var(--claude),var(--claude-2),var(--codex)');
context.fixture.usage={hours:[{auth_index:'old',requests:3}]};
assert.equal(context.seriesColor('codex:removed:old'),'var(--codex-3)');
assert.equal(context.seriesColor('codex:a2'),'var(--codex-2)');
set({...snapshot(),providers:[
  {id:'claude-api-key',name:'Anthropic API key',accent:'neutral',accounts:[{key:'apikey-a',label:'Key ••••7Qa'}]},
  {id:'claude',name:'Claude',accent:'claude',accounts:[{key:'z.json',email:B}]},
  {id:'zeta',name:'zeta',accent:'neutral',accounts:[{key:'z-1.json',email:'z@example.test'}]},
  {id:'mystery',name:'mystery',accent:'neutral',accounts:[{key:'m-1.json',email:'m@example.test'}]}]});
assert.equal(['claude:z.json','claude-api-key:apikey-a','mystery:m-1.json','zeta:z-1.json'].map(k=>context.seriesColor(k)).join(),
  'var(--claude),var(--claude-2),var(--blue),var(--blue-2)');
// Every family defines all four shades in both themes.
for(const name of ['codex','claude','xai','blue'])for(const n of [3,4])assert.match(css,new RegExp(`:root\\{[^}]*--${name}-${n}:#[0-9a-f]{6}`),name+n);
for(const name of ['codex','claude','xai','blue'])assert.match(css,new RegExp(`\\[data-theme=light\\]\\{[^}]*--${name}-3:#[0-9a-f]{6}`),name);
assert.match(css,/:root\{[^}]*--blue-2:#[0-9a-f]{6}/);assert.match(css,/\[data-theme=light\]\{[^}]*--blue-2:#[0-9a-f]{6}/);
for(const name of ['gemini','meta','antigravity','kimi','devin','compat'])for(const n of [3,4])assert.match(css,new RegExp(`--${name}-${n}:color-mix\\(`),name+n);
// The widget legend receives the same stable account colours and unambiguous labels.
{
  set(snapshot());const {historyKeys}=require('./helpers/board-widgets.cjs');
  const keys=historyKeys(context);assert(keys.some(k=>k.color==='var(--codex)'&&k.title==='Codex · '+A));
  context.fixture.watch_accounts[1].email='owner@elsewhere.test';
  const names=historyKeys(context).filter(k=>k.provider==='claude').map(k=>k.name);
  assert(names.includes(A));assert(names.includes('owner@elsewhere.test'));
}
set(snapshot());
// Before the gateway's first snapshot, routing is unknown: nothing is "off" and no header claims appear.
const loading=snapshot();
loading.gateway={online:null,accounts:[],claude_accounts:[]};
for(const a of loading.watch_accounts){a.routing_id=null;a.routing_enabled=null;a.runtime_available=null;}
set(loading);
context.renderWatch(loading);
assert.equal($('claude-status').innerHTML,'');
assert.doesNotMatch($('watch-grid').innerHTML,/is-off/);
assert.equal(($('watch-grid').innerHTML.match(/class="unknown" aria-checked="mixed"/g)||[]).length,2);
assert.match(context.providerChip('claude','c1',null),/<\/i><span>—<\/span><\/span>$/);
set(snapshot());
assert.match(context.providerChip('claude','missing',null),/Removed account/);
context.fixture.watch_accounts[1].routing_enabled=false;
context.renderWatch(context.fixture);
assert.match($('watch-grid').innerHTML,/claude-card is-off/);

console.log('Gateway colours UI: tokens, account shades and loading state passed');
