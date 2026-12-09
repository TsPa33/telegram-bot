// PartsBond in the Warehouse VIN form, end to end in a browser with a synthetic provider. No network, no credits.
// A refusal (code 5) is followed by one-click «Повторити запит»; no reconciliation in the form; the catalogue is
// loaded with a real node counter; the car is created with the refreshed catalogue version.
import {chromium,expect} from '@playwright/test';
import assert from 'node:assert/strict';
import {mkdir} from 'node:fs/promises';
const ORIGIN=process.env.PB_ORIGIN||'http://127.0.0.1:5181';
await mkdir('test-results',{recursive:true});
const VIN='YV4L12RK9N1019820', CHOICE='signed-choice-token', SHA='b'.repeat(64);
const browser=await chromium.launch({args:['--no-sandbox']});
try{
 for(const width of [1280,390]){
  const page=await browser.newPage({viewport:{width,height:900}});
  const errors=[],external=[],calls={paid:0,epcStart:0,create:0};let polls=0,paidState='none',created=null;
  page.on('pageerror',e=>errors.push(e.message));page.on('request',r=>{if(!r.url().startsWith(ORIGIN))external.push(r.url())});
  const state=()=>({vin:VIN,paid_allowed:true,uncertain:0,job:null,package:null,
    saved:{vin:paidState==='saved',tree:false,structures:0,nodes_total:0,nodes_loaded:0,complete:false},
    estimate:paidState==='saved'?{credits:459,exact:false,requests:null}:{credits:539,exact:false,requests:null},
    budget:{available_credits:paidState==='none'?600:paidState==='refused'?520:440,budget_credits:840,reserved_credits:240,api_enabled:true},
    ...(paidState==='refused'?{vin_attempt:{status:'refused',provider_code:5,provider_message:'сервіс зайнятий',busy:true,can_retry:true}}:{})});
  const job=n=>n<2?{status:'running',stage:'tree',structures:12+n*20,total:null,loaded:0}:n<5?{status:'running',stage:'parts',total:299,loaded:[150,250,299][n-2]}:
    n<6?{status:'building',stage:'oem',total:299,loaded:299}:{status:'ready',stage:'ready',total:299,loaded:299,spent:416,package:{parts:812,oem:1033,tree:{leaves:299,loaded:299,complete:true}}};
  await page.route('**/api/v1/**',route=>{
   const url=new URL(route.request().url()),method=route.request().method(),path=url.pathname.replace('/api/v1','');
   if(path==='/vehicles/vin/decode')return route.fulfill({json:{vin:VIN,source:'unavailable',vehicle:{},message:'Збережених характеристик VIN немає.',resolution_context:'ctx-empty',live_data_received:false,partsbond:state()}});
   if(path==='/vehicles/vin/partsbond/decode'){
    calls.paid++;const body=route.request().postDataJSON();assert.equal(body.confirmed,true);
    if(calls.paid===1){paidState='refused';return route.fulfill({status:409,json:{detail:'Сервіс тимчасово недоступний'}})}
    paidState='saved';
    return route.fulfill({json:{vin:VIN,source:'PartsBond',vehicle:{manufacturer:'VOLVO',model:'XC40',year:'2022',fuel_type:'Бензин',drive_type:'AWD'},additional:{},
     resolution_context:'ctx-paid',live_data_received:true,cache_source:'partsbond',plan_parts_identities:[],partsbond:state()}});
   }
   if(path==='/vehicles/vin/partsbond/epc'&&method==='POST'){calls.epcStart++;const b=route.request().postDataJSON();
    assert.equal(b.vin_resolution.choice,CHOICE);assert.equal(b.max_credits,459);assert.equal(b.allow_partial,false);
    return route.fulfill({json:{...state(),job:{status:'queued',stage:'tree'}}})}
   if(path==='/vehicles/vin/partsbond/epc')return route.fulfill({json:{...state(),job:job(polls++)}});
   if(path==='/vehicles/vin/resolution')return route.fulfill({json:{items:[{kind:'passenger',manufacturer_id:120,model_id:15000,source_modification_id:9001,
     manufacturer:'VOLVO',model:'XC40 (536)',modification:'B4 AWD',choice:CHOICE,matches:{}}],models:[],next_after:null,search_complete:true,questions:[],review:[],status:'exact',automatic:CHOICE}});
   if(path==='/vehicles/vin/resolution-graph')return route.fulfill({json:{status:'exact',source_snapshot_sha:polls>=6?SHA:'a'.repeat(64),counts:{categories:11,positions:812}}});
   if(path==='/vehicles'&&method==='POST'){calls.create++;created=route.request().postDataJSON();return route.fulfill({status:201,json:{id:'car-1',vin:VIN}})}
   return route.fulfill({status:404,json:{detail:'not in fixture: '+method+' '+path}});
  });
  await page.goto(ORIGIN+'/tests/partsbond-intake.html');
  const form=page.getByRole('region',{name:'Додавання автомобіля за VIN'});
  await form.getByLabel('VIN',{exact:true}).fill(VIN);await form.getByRole('button',{name:'Визначити автомобіль'}).click();
  await form.getByRole('button',{name:'Отримати дані PartsBond'}).click();
  await expect(form).toContainText('Сервіс тимчасово недоступний');
  await expect(form.getByRole('button',{name:'Повторити запит'})).toBeEnabled();
  for(const gone of ['Підтвердити звірку','Баланс не змінився','Кредит списано','Звірити баланс'])await expect(form.getByText(gone)).toHaveCount(0);
  await expect(form.getByRole('alert').filter({hasText:'Сервіс тимчасово недоступний'})).toHaveCount(1);   // shown once
  await page.screenshot({path:`test-results/partsbond-refused-${width}.png`,fullPage:true});
  await form.getByRole('button',{name:'Повторити запит'}).click();
  await expect(form.getByRole('checkbox',{name:/Завантажити каталог запчастин/})).toBeChecked();
  assert.equal(calls.paid,2);
  await form.getByRole('button',{name:'Додати автомобіль',exact:true}).click();
  await expect(form.locator('.vin-stages')).toContainText('150/299 вузлів');
  await expect(form.locator('.vin-stage-active')).toHaveCount(1);
  await page.screenshot({path:`test-results/partsbond-progress-${width}.png`,fullPage:true});
  await expect(page.locator('#created')).toHaveText('Створено car-1',{timeout:20000});
  assert.deepEqual(calls,{paid:2,epcStart:1,create:1});
  assert.equal(created.vin,VIN);assert.equal(created.vin_resolution.choice,CHOICE);assert.equal(created.vin_resolution.graph_sha,SHA);
  assert.deepEqual(errors,[]);assert.deepEqual(external,[]);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'no horizontal overflow');
  console.log(`PASS ${width}px: refusal → one-click repeat (2 paid calls), no reconciliation, 150/299 progress, created with refreshed graph`);
  await page.close();
 }
}finally{await browser.close();}
