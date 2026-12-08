// UX-001/UX-003 behaviour on synthetic mocks: independent family/mode, persistence across reload and navigation,
// dialog inheriting the root palette, keyboard/touch picker, no horizontal overflow. No backend; data writes are refused by the mock.
// Usage: node tests/uiux-themes-browser.mjs   (vite dev on UIUX_BASE, default http://127.0.0.1:5223)
import {chromium,expect} from '@playwright/test';import assert from 'node:assert/strict';
import {answer} from './fixtures/uiux-mock-api.mjs';
const base=process.env.UIUX_BASE||'http://127.0.0.1:5223';
const b=await chromium.launch();
const check=(name,fn)=>fn().then(()=>console.log('ok  ',name),e=>{console.log('FAIL',name,'\n',e.message);process.exitCode=1;});
async function context(width=1440,init,arg){const c=await b.newContext({baseURL:base,viewport:{width,height:900},hasTouch:width<600});
 if(init)await c.addInitScript(init,arg);const writes=[];
 await c.route('**/api/v1/**',async r=>{const q=r.request(),a=answer(q.url(),q.method()),e=a&&a.status&&a.body;if(q.method()!=='GET'&&!q.url().includes('/pricing/guidance'))writes.push(q.url());
  await r.fulfill({status:e?a.status:200,contentType:'application/json',body:JSON.stringify(e?a.body:(a??{items:[],total:0}))});});
 const p=await c.newPage();const errors=[];p.on('pageerror',e=>errors.push(e.message));return {c,p,errors,writes};}
const root=p=>p.evaluate(()=>[document.documentElement.dataset.nightStyle,document.documentElement.dataset.theme]);
const pick=async(p,label)=>{await p.locator('[data-theme-picker-trigger]').click();await p.getByRole('option',{name:new RegExp(label)}).click();};
try{
 await check('family survives Day/Night, mode survives family change, reload and navigation keep both',async()=>{
  const {c,p,errors,writes}=await context(1440,()=>{if(!sessionStorage.getItem('s')){localStorage.clear();localStorage.setItem('warehouse.theme','light');sessionStorage.setItem('s','1');}});
  await p.goto('/');await expect(p.locator('[data-theme-picker-trigger]')).toBeVisible();
  assert.deepEqual(await root(p),['onyx','light'],'legacy Day user (no stored family) keeps the neutral Day = Onyx');
  assert.equal(await p.evaluate(()=>localStorage.getItem('warehouse.nightStyle')),'onyx','resolved default persisted once');
  await pick(p,'Midnight Gold');assert.deepEqual(await root(p),['gold','light'],'choosing a family keeps Day');
  await p.getByRole('button',{name:'Ніч',exact:true}).click();assert.deepEqual(await root(p),['gold','dark'],'Night keeps Midnight Gold');
  await expect(p.getByRole('button',{name:'Ніч',exact:true})).toHaveAttribute('aria-pressed','true');
  await p.getByRole('button',{name:'День',exact:true}).click();assert.deepEqual(await root(p),['gold','light']);
  await pick(p,'Forest Slate');await p.getByRole('button',{name:'Ніч',exact:true}).click();
  const search=p.getByPlaceholder(/Назва, OEM або артикул/).first();await search.fill('синтетичний запит');
  await p.getByRole('button',{name:'День',exact:true}).click();await p.getByRole('button',{name:'Ніч',exact:true}).click();
  assert.equal(await search.inputValue(),'синтетичний запит','switching appearance never resets the search');
  await p.reload();assert.deepEqual(await root(p),['forest','dark'],'reload');
  for(const route of ['/vehicles','/inventory','/']){await p.getByRole('link',{name:route==='/vehicles'?'Автомобілі':route==='/inventory'?'Склад':'Пошук запчастин',exact:true}).first().click();
   await p.waitForTimeout(250);assert.deepEqual(await root(p),['forest','dark'],'navigation '+route);}
  assert.deepEqual(errors,[]);assert.deepEqual(writes,[]);await c.close();});

 await check('vehicle dialog and picker popover use the root palette in Day and Night',async()=>{
  for(const [family,mode] of [['forest','light'],['gold','light'],['gold','dark'],['onyx','dark']]){
   const {c,p,errors}=await context(1440,([f,m])=>{localStorage.setItem('warehouse.theme',m);localStorage.setItem('warehouse.nightStyle',f);},[family,mode]);
   await p.goto('/vehicles');await p.getByRole('button',{name:'Додати автомобіль',exact:true}).first().click();
   const dialog=p.locator('dialog.vin-intake-dialog');await expect(dialog).toBeVisible();
   const [bg,surface,pressedBg,fill,reason]=await p.evaluate(()=>{const d=document.querySelector('dialog.vin-intake-dialog'),probe=document.createElement('i');probe.style.color='var(--color-surface)';document.body.append(probe);
    const surface=getComputedStyle(probe).color;probe.style.color='var(--color-accent-strong)';const fill=getComputedStyle(probe).color;probe.remove();
    return [getComputedStyle(d).backgroundColor,surface,getComputedStyle(d.querySelector('.vin-mode [aria-pressed=true]')).backgroundColor,fill,d.querySelector('.vin-disabled-reason')?.textContent];});
   assert.equal(bg,surface,`${family}/${mode} dialog background follows --color-surface`);assert.equal(pressedBg,fill,`${family}/${mode} active method follows the family accent`);
   assert.match(reason||'',/VIN/,'disabled reason is visible');
   await expect(p.getByRole('button',{name:'Додати автомобіль',exact:true}).last()).toBeDisabled();
   await p.getByRole('button',{name:'Вручну',exact:true}).click();await expect(p.getByRole('button',{name:'Вручну',exact:true})).toHaveAttribute('aria-pressed','true');
   await p.keyboard.press('Escape');await expect(dialog).toBeHidden();assert.deepEqual(await root(p),[family,mode],'closing the dialog keeps appearance');
   assert.deepEqual(errors,[]);await c.close();}});

 await check('picker keyboard: arrows, Home/End, Enter, Escape, focus return; touch at 390 without overflow',async()=>{
  const {c,p}=await context(1440,()=>{localStorage.setItem('warehouse.theme','light');localStorage.setItem('warehouse.nightStyle','onyx');});
  await p.goto('/');const trigger=p.locator('[data-theme-picker-trigger]');await trigger.focus();await p.keyboard.press('ArrowDown');
  const list=p.getByRole('listbox',{name:'Стиль оформлення'});await expect(list).toBeFocused();await p.keyboard.press('End');await p.keyboard.press('Enter');
  await expect(list).toBeHidden();await expect(trigger).toBeFocused();assert.deepEqual(await root(p),['forest','light']);
  await p.keyboard.press('Enter');await expect(list).toBeVisible();await p.keyboard.press('Home');await p.keyboard.press('Escape');
  await expect(list).toBeHidden();await expect(trigger).toBeFocused();assert.deepEqual(await root(p),['forest','light'],'Escape does not change the family');
  await expect(trigger).toHaveAttribute('aria-label','Стиль оформлення: Forest Slate');await c.close();
  for(const width of [320,390]){const t=await context(width,()=>{localStorage.setItem('warehouse.theme','dark');localStorage.setItem('warehouse.nightStyle','gold');});
   await t.p.goto('/');await t.p.locator('[data-theme-picker-trigger]').tap();const box=await t.p.getByRole('listbox').boundingBox();
   assert(box.x>=0&&box.x+box.width<=width,'popover inside viewport at '+width);await t.p.getByRole('option',{name:/Onyx/}).tap();
   assert.deepEqual(await root(t.p),['onyx','dark']);assert(await t.p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'no horizontal scroll at '+width);await t.c.close();}});
}finally{await b.close();}
