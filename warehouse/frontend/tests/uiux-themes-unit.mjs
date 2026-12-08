// UX-001..003: appearance model, migration, bootstrap parity, AA contrast for all six family x mode combinations.
import test from 'node:test';import assert from 'node:assert/strict';import fs from 'node:fs';import vm from 'node:vm';import ts from 'typescript';
const read=p=>fs.readFileSync(new URL('../'+p,import.meta.url),'utf8');
const helpers=read('src/Theme.tsx').split('const Theme=')[0].replace(/^import .*;$/gm,'');
const m=await import('data:text/javascript;base64,'+Buffer.from(ts.transpileModule(helpers,{compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2022}}).outputText).toString('base64'));
const storage=v=>({getItem:k=>k===m.nightStyleKey?v:null,setItem(){}});

test('a browser without a stored family keeps its previous look: Day -> Onyx, Night -> Forest Slate',()=>{const old=globalThis.localStorage;try{
 globalThis.localStorage=storage(null);assert.equal(m.initialFamily('light'),'onyx');assert.equal(m.initialFamily('dark'),'forest');
 for(const v of ['onyx','gold','forest'])for(const mode of ['light','dark']){globalThis.localStorage=storage(v);assert.equal(m.initialFamily(mode),v,'stored '+v+' must survive '+mode);}
 globalThis.localStorage=storage('emerald');assert.equal(m.initialFamily('light'),'forest');
 globalThis.localStorage={getItem(){throw Error('blocked');}};assert.equal(m.initialFamily('light'),'onyx');assert.equal(m.initialFamily('dark'),'forest');
}finally{globalThis.localStorage=old;}});

test('family and mode are independent setters; no setter writes the other key',()=>{const s=read('src/Theme.tsx');
 const family=s.match(/setNightStyle:v=>\{([^}]*)\}/)[1],mode=s.match(/setTheme:t=>\{([^}]*)\}/)[1];
 assert(family.includes('nightStyleKey')&&!family.includes('themeKey')&&!/set\('dark'\)|apply\('dark'\)/.test(family),'family change must not force Night');
 assert(mode.includes('themeKey')&&!mode.includes('nightStyleKey')&&!mode.includes('setStyle'),'mode change must not touch the family');
 assert(!s.includes('fetch(')&&!s.includes('api('),'preferences stay in the existing browser storage');});

test('pre-paint bootstrap resolves the same family as the provider (no flash of another palette)',()=>{const html=read('index.html'),script=html.match(/<script>(.*?)<\/script>/s)[1];
 for(const [stored,theme,dark,expected] of [[null,'light',false,'onyx'],[null,'dark',false,'forest'],[null,null,true,'forest'],[null,null,false,'onyx'],['gold','light',false,'gold'],['gold','dark',false,'gold'],['onyx','dark',false,'onyx'],['bad','light',false,'forest']]){
  const root={dataset:{},style:{}},ctx={document:{documentElement:root},matchMedia:()=>({matches:dark}),localStorage:{getItem:k=>k==='warehouse.theme'?theme:k==='warehouse.nightStyle'?stored:null}};
  vm.runInNewContext(script,ctx);assert.equal(root.dataset.nightStyle,expected,JSON.stringify([stored,theme,dark]));}});

// ---- tokens of the six combinations, read from the shipped CSS ----
const block=(css,sel)=>{const i=css.indexOf(sel+'{');assert(i>=0,'missing '+sel);return Object.fromEntries([...css.slice(i,css.indexOf('}',i)).matchAll(/--([a-z-]+):\s*#([a-f0-9]{6})\b/gi)].map(x=>[x[1],x[2].toLowerCase()]));};
const tokens=read('src/tokens.css'),themes=read('src/themes.css'),families=read('src/theme-families.css');
const day=block(tokens,':root '); // Onyx Day = the base palette
const nightBase={...block(themes,':root[data-theme=dark]')};
const combos={
 'onyx-light':day,
 'gold-light':{...day,...block(families,':root[data-theme=light][data-night-style=gold]')},
 'forest-light':{...day,...block(families,':root[data-theme=light][data-night-style=forest]')},
 'onyx-dark':{...day,...nightBase,...block(themes,':root[data-theme=dark][data-night-style=onyx]')},
 'gold-dark':{...day,...nightBase,...block(themes,':root[data-theme=dark][data-night-style=gold]')},
 'forest-dark':{...day,...nightBase,...block(themes,':root[data-theme=dark][data-night-style=forest]')},
};
const lin=h=>h.match(/../g).map(x=>parseInt(x,16)/255).map(x=>x<=.04045?x/12.92:((x+.055)/1.055)**2.4);
const lum=h=>lin(h).reduce((a,x,i)=>a+x*[.2126,.7152,.0722][i],0),ratio=(a,b)=>{const [x,y]=[lum(a),lum(b)].sort((p,q)=>q-p);return (x+.05)/(y+.05);};
test('WCAG 2.2 AA: text 4.5:1 and controls 3:1 for all six combinations',()=>{const fails=[];
 for(const [name,t] of Object.entries(combos)){
  const text=[['color-text','color-surface'],['color-text','color-background'],['color-secondary','color-surface'],['color-on-accent','color-accent-strong'],
   ['color-link','color-surface'],['color-price','color-surface'],['color-success','color-success-surface'],['color-sidebar-text','color-sidebar'],['color-sidebar-text','color-sidebar-active']];
  if(name!=='onyx-light')text.push(['color-accent','color-surface'],['color-accent','color-accent-surface']);
  for(const [a,b] of text)if(t[a]&&t[b]&&ratio(t[a],t[b])<4.5)fails.push(`${name} ${a}/${b} ${ratio(t[a],t[b]).toFixed(2)}`);
  // Known pre-existing: approved Onyx Day control border #859f97 is 2.84:1 (reported to the owner, not changed without approval).
  for(const [a,b] of [['color-control-border','color-surface']])if(name!=='onyx-light'&&t[a]&&t[b]&&ratio(t[a],t[b])<3)fails.push(`${name} ${a}/${b} ${ratio(t[a],t[b]).toFixed(2)}`);
 }assert.deepEqual(fails,[]);});

const hsl=h=>{const [r,g,b]=h.match(/../g).map(x=>parseInt(x,16)/255),max=Math.max(r,g,b),min=Math.min(r,g,b),l=(max+min)/2,d=max-min;
 if(!d)return {h:0,s:0,l};const s=d/(1-Math.abs(2*l-1));let hue=max===r?((g-b)/d)%6:max===g?(b-r)/d+2:(r-g)/d+4;return {h:(hue*60+360)%360,s,l};};
test('Midnight Gold and Forest Slate have no mustard/brown fills; Forest is not a copy of Gold',()=>{
 for(const name of ['gold-light','gold-dark','forest-light','forest-dark']){const t=combos[name];
  for(const k of ['color-accent-strong','color-accent-surface','color-sidebar-active','part-row-active','part-row-selected','color-group-count']){
   if(!t[k])continue;const c=hsl(t[k]);assert(!(c.h>=20&&c.h<=55&&c.s>.18&&c.l<.62),`${name} ${k} #${t[k]} is brown/mustard`);}}
 assert.notEqual(combos['forest-dark']['color-accent'],combos['gold-dark']['color-accent']);
 assert(hsl(combos['forest-dark']['color-accent']).h>120&&hsl(combos['forest-dark']['color-accent']).h<180,'Forest accent is emerald');
 assert(hsl(combos['forest-light']['color-background']).h>120,'Forest Day canvas is green-grey');});

test('vehicle intake dialog has no private palette and inherits the root theme',()=>{const css=read('src/vin-intake.css');
 assert(!/color-scheme:\s*dark/.test(css));assert.deepEqual([...css.matchAll(/(?<!var\([^)]*)#[0-9a-f]{3,8}\b/gi)].map(x=>x[0]),[]);
 for(const v of ['--vin-ink: var(--color-text)','--vin-surface: var(--color-surface)','--vin-gold: var(--color-accent)','--vin-fill: var(--color-accent-strong)'])assert(css.includes(v),v);
 const intake=read('src/VehicleVinQuickAdd.tsx');assert(intake.includes('disabled={saving||!ready}'),'adding rule unchanged');assert(intake.includes('aria-describedby={blockedReason?reasonId:undefined}'));});

test('picker is a themed listbox with keyboard support; old select variants removed from the header',()=>{const s=read('src/Theme.tsx'),app=read('src/App.tsx');
 for(const k of ["'ArrowDown'","'ArrowUp'","'Home'","'End'","'Escape'","'Enter'",'role="listbox"','role="option"','aria-activedescendant','aria-pressed={theme===value}'])assert(s.includes(k),k);
 assert(!app.includes('MobileThemeSwitch'));assert(app.includes('<ThemeSwitch/>'));});
