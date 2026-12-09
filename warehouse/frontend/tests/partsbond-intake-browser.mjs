// PartsBond in the Warehouse VIN form, end to end in a browser with a synthetic provider. No network, no credits.
// Control case: Volvo XC60 II B5 Mild-Hybrid AWD. The VIN already has local characteristics from another source and TecDoc has
// no exact modification. The owner still gets PartsBond (a «busy» refusal, then one-click repeat), the EPC loads with a real
// node counter and the car is created WITHOUT any TecDoc choice. Another client then gets the same saved data with no payment.
import {chromium,expect} from '@playwright/test';
import assert from 'node:assert/strict';
import {mkdir} from 'node:fs/promises';
const ORIGIN=process.env.PB_ORIGIN||'http://127.0.0.1:5181';
await mkdir('test-results',{recursive:true});
const VIN='YV4A22RL1K9990001';
const LOCAL={manufacturer:'VOLVO',model:'XC60',year:'2019'};                       // what another source already said
const FACTORY={manufacturer:'VOLVO',model:'XC60 II',year:'2019',fuel_type:'Бензин',drive_type:'AWD',engine:'B5 Mild-Hybrid'};
const OWN={kind:'passenger',source:'partsbond_vin',brand:'volvos',mcid:'opaque==',manufacturer:'VOLVO',model:'XC60 II',name:'B5 Mild-Hybrid AWD'};
const browser=await chromium.launch({args:['--no-sandbox']});

async function fixture(page,role){
 const calls={paid:0,epcStart:0,create:0,other:[]},seen={};let polls=0,stage=role==='owner'?'local':'shared';
 const state=()=>({vin:VIN,paid_allowed:role==='owner',uncertain:0,job:null,
  package:stage==='shared'?{sha256:'c'.repeat(64),identity:OWN,parts:812,complete:true,nodes_total:299,nodes_loaded:299}:null,
  saved:{vin:stage!=='local'&&stage!=='refused',tree:stage==='shared',structures:stage==='shared'?44:0,nodes_total:stage==='shared'?299:0,nodes_loaded:stage==='shared'?299:0,complete:stage==='shared'},
  estimate:stage==='shared'?{credits:0,exact:true,requests:0}:stage==='vin'?{credits:459,exact:false,requests:null}:{credits:539,exact:false,requests:null},
  ...(role==='owner'?{budget:{available_credits:stage==='local'?520:stage==='refused'?440:360,budget_credits:840,reserved_credits:320,api_enabled:true}}:{}),
  ...(stage==='refused'?{vin_attempt:{status:'refused',provider_code:5,provider_message:'сервіс зайнятий',busy:true,can_retry:true}}:{})});
 const job=n=>n<1?{status:'running',stage:'tree',structures:21,total:null,loaded:0}:n<4?{status:'running',stage:'parts',total:299,loaded:[150,250,299][n-1]}:
  n<5?{status:'building',stage:'oem',total:299,loaded:299}:{status:'ready',stage:'ready',total:299,loaded:299,spent:416,package:{parts:812,oem:1033,tree:{leaves:299,loaded:299,complete:true}}};
 await page.route('**/api/v1/**',route=>{
  const url=new URL(route.request().url()),method=route.request().method(),path=url.pathname.replace('/api/v1','');
  if(path==='/vehicles/vin/decode'){const local=role==='owner'&&stage!=='shared';   // after the catalogue: the shared factory data
   return route.fulfill({json:{vin:VIN,source:local?'Plan.Parts':'Заводський каталог за VIN',
   vehicle:local?LOCAL:FACTORY,additional:{},resolution_context:local?'ctx-'+role:'ctx-fresh-'+role,live_data_received:true,cached:true,
   cache_source:local?'saved_answer':'factory',plan_parts_identities:[],partsbond:state()}});}
  if(path==='/vehicles/vin/partsbond/decode'){
   calls.paid++;assert.equal(role,'owner','another client never buys');
   if(calls.paid===1){stage='refused';return route.fulfill({status:409,json:{detail:'Сервіс тимчасово недоступний'}})}
   stage='vin';
   return route.fulfill({json:{vin:VIN,source:'PartsBond',vehicle:FACTORY,additional:{},resolution_context:'ctx-paid',live_data_received:true,cache_source:'partsbond',plan_parts_identities:[],partsbond:state()}});
  }
  if(path==='/vehicles/vin/partsbond/epc'&&method==='POST'){calls.epcStart++;seen.epc=route.request().postDataJSON();return route.fulfill({json:{...state(),job:{status:'queued',stage:'tree'}}})}
  if(path==='/vehicles/vin/partsbond/epc'){const j=job(polls++);if(j.status==='ready')stage='shared';return route.fulfill({json:{...state(),job:j}})}
  if(path==='/vehicles/vin/resolution')return route.fulfill({json:{items:[],models:[],next_after:null,search_complete:true,questions:[],review:[],status:'absent',automatic:null}});
  if(path==='/vehicles'&&method==='POST'){calls.create++;seen.create=route.request().postDataJSON();return route.fulfill({status:201,json:{id:'car-'+role,vin:VIN}})}
  calls.other.push(method+' '+path);
  return route.fulfill({status:404,json:{detail:'not in fixture'}});
 });
 return {calls,seen};
}

try{
 for(const width of [1280,390]){
  // 1. the owner: local characteristics, no TecDoc modification, PartsBond bought and the car created from it
  const page=await browser.newPage({viewport:{width,height:900}});
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  const {calls,seen}=await fixture(page,'owner');
  await page.goto(ORIGIN+'/tests/partsbond-intake.html');
  const form=page.getByRole('region',{name:'Додавання автомобіля за VIN'});
  await form.getByLabel('VIN',{exact:true}).fill(VIN);await form.getByRole('button',{name:'Визначити автомобіль'}).click();
  await expect(form).toContainText('VOLVO · XC60 · 2019');                                       // local characteristics are shown
  await expect(form.getByRole('button',{name:'Отримати дані PartsBond'})).toBeEnabled();         // and PartsBond is still offered
  await form.getByRole('button',{name:'Отримати дані PartsBond'}).click();
  await expect(form).toContainText('Сервіс тимчасово недоступний');
  for(const gone of ['Підтвердити звірку','Баланс не змінився','Кредит списано'])await expect(form.getByText(gone)).toHaveCount(0);
  await form.getByRole('button',{name:'Повторити запит'}).click();
  await expect(form).toContainText('VOLVO · XC60 II · 2019');
  await expect(form.getByRole('checkbox',{name:/Завантажити каталог запчастин/})).toBeChecked();   // no TecDoc modification needed
  await expect(form.getByLabel('Доступні модифікації')).toHaveCount(0);
  await form.getByRole('button',{name:'Додати автомобіль',exact:true}).click();
  await expect(form.locator('.vin-stages')).toContainText('150/299 вузлів');
  await page.screenshot({path:`test-results/partsbond-progress-${width}.png`,fullPage:true});
  await expect(page.locator('#created')).toHaveText('Створено car-owner',{timeout:20000});
  assert.deepEqual({paid:calls.paid,epcStart:calls.epcStart,create:calls.create},{paid:2,epcStart:1,create:1});
  assert.deepEqual(seen.epc,{vin:VIN,max_credits:360,allow_partial:false});                       // no modification; the CRM budget is the limit
  assert.equal(seen.create.vin,VIN);assert.equal(seen.create.vin_resolution.context,'ctx-fresh-owner');   // context refreshed after the long load
  assert.equal(seen.create.model,'XC60 II');
  assert.equal(seen.create.vin_resolution.choice,undefined);assert.equal(seen.create.vin_resolution.graph_sha,undefined);
  assert(!calls.other.some(c=>/resolution-graph/.test(c)),'no TecDoc graph is required');
  assert.deepEqual(errors,[]);assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await page.close();

  // 2. another client: the same VIN comes from the shared catalogue, nothing is bought, no catalogue walk is started
  const other=await browser.newPage({viewport:{width,height:900}});
  const otherErrors=[];other.on('pageerror',e=>otherErrors.push(e.message));
  const shared=await fixture(other,'other');
  await other.goto(ORIGIN+'/tests/partsbond-intake.html');
  const form2=other.getByRole('region',{name:'Додавання автомобіля за VIN'});
  await form2.getByLabel('VIN',{exact:true}).fill(VIN);await form2.getByRole('button',{name:'Визначити автомобіль'}).click();
  await expect(form2).toContainText('VOLVO · XC60 II · 2019');
  await expect(form2).toContainText('Заводський каталог з бази CarPot: 812 позицій');
  await expect(form2).toContainText('Нових платних запитів не буде');
  await expect(form2.getByRole('button',{name:/PartsBond|Повторити запит/})).toHaveCount(0);
  await other.screenshot({path:`test-results/partsbond-shared-${width}.png`,fullPage:true});
  await form2.getByRole('button',{name:'Додати автомобіль',exact:true}).click();
  await expect(other.locator('#created')).toHaveText('Створено car-other',{timeout:20000});
  assert.deepEqual({paid:shared.calls.paid,epcStart:shared.calls.epcStart,create:shared.calls.create},{paid:0,epcStart:0,create:1});
  assert.deepEqual(otherErrors,[]);
  await other.close();
  // 3. an unavailable action always says why: here the CRM daily limit of the owner is used up
  const blocked=await browser.newPage({viewport:{width,height:900}});
  await blocked.route('**/api/v1/**',route=>route.fulfill({json:{vin:VIN,source:'unavailable',vehicle:{},message:'Збережених характеристик VIN немає.',resolution_context:'ctx',
   live_data_received:false,partsbond:{vin:VIN,paid_allowed:true,uncertain:0,job:null,package:null,saved:{vin:false,tree:false,structures:0,nodes_total:0,nodes_loaded:0,complete:false},
   estimate:{credits:539,exact:false,requests:null},budget:{available_credits:520,budget_credits:840,reserved_credits:320,api_enabled:true,
   blocked_reason:'Вичерпано денний ліміт VIN-запитів (10/10). Змініть ліміт у CRM'}}}}));
  await blocked.goto(ORIGIN+'/tests/partsbond-intake.html');
  const form3=blocked.getByRole('region',{name:'Додавання автомобіля за VIN'});
  await form3.getByLabel('VIN',{exact:true}).fill(VIN);await form3.getByRole('button',{name:'Визначити автомобіль'}).click();
  await expect(form3).toContainText('Вичерпано денний ліміт VIN-запитів (10/10). Змініть ліміт у CRM');
  await expect(form3.getByRole('button',{name:'Отримати дані PartsBond'})).toBeDisabled();
  await blocked.close();
  console.log(`PASS ${width}px: local data + no TecDoc → PartsBond (busy → one-click repeat) → EPC 150/299 → car created without modification; other client: same data, 0 paid`);
 }
}finally{await browser.close();}
