import {useContext,useEffect,useRef,useState} from 'react';
import {api,type Row} from './api';
import {useCan,TeamIdentity} from './permissions';
import {CarFront,Check,RefreshCw} from 'lucide-react';
import './universal-generator.css';
export default function UniversalPlanGenerator({vehicle,revision,onSaved,onWorking}:{vehicle:Row;revision:number;onSaved:()=>void;onWorking?:(value:boolean)=>void}){
 const can=useCan(),who=useContext(TeamIdentity),guard=useRef(false),epoch=useRef(0);
 const [saved,setSaved]=useState<Row|null>(null),[phase,setPhase]=useState('loading'),[preview,setPreview]=useState<Row|null>(null),[error,setError]=useState(''),[sources,setSources]=useState<Row|null>(null);
 const [lastUpdate,setLastUpdate]=useState<Row|null>(null);
 const [oracleAdded,setOracleAdded]=useState<number|null>(null);
 const storageKey='warehouse.catalogue.generate.2:'+JSON.stringify([who?.id,who?.workspace_account_id,vehicle.id]);
 const pending=useRef<Row|null>(null);
 useEffect(()=>{let active=true;epoch.current++;setPhase('loading');setError('');setPreview(null);setSources(null);setLastUpdate(null);onWorking?.(false);
  try{pending.current=JSON.parse(sessionStorage.getItem(storageKey)||'null')}catch{pending.current=null}
  api(`/vehicles/${vehicle.id}/dismantling-v3`).then(r=>{if(active){setSaved(r);setPhase(r.total?'work':'start');onWorking?.(!!r.total)}}).catch(e=>{if(active){setError(e.message);setPhase('start')}});return()=>{active=false;epoch.current++};
 },[vehicle.id,revision,storageKey]);
 useEffect(()=>{setOracleAdded(null)},[vehicle.id]);
 const base=`/vehicles/${vehicle.id}/dismantling-v3`;
 async function persist(report:Row){
  const ticket=epoch.current;setPhase('saving');
  const body=pending.current||{facts:[],universal:true,token:report.token,request_key:crypto.randomUUID(),confirm:true};pending.current=body;
  try{sessionStorage.setItem(storageKey,JSON.stringify(body))}catch{/* The same in-memory key remains available for retry. */}
  let update:Row;
  try{update=await api(base+'/save','POST',body)}catch(e){if(typeof (e as Row).status==='number'&&(e as Row).status<500){pending.current=null;try{sessionStorage.removeItem(storageKey)}catch{}}throw e}if(ticket!==epoch.current)return;
  pending.current=null;try{sessionStorage.removeItem(storageKey)}catch{}
  const result=await api(base);if(ticket!==epoch.current)return;setSaved(result);setPreview(null);setLastUpdate(update);setPhase('result');onWorking?.(false);
 }
 async function refreshOracle(){
  if(guard.current)return;
  guard.current=true;setError('');setOracleAdded(null);setPhase('generating');
  const ticket=epoch.current;
  try{
   const result=await api(`/vehicles/${vehicle.id}/oracle-catalogue-refresh`,'POST',{});
   if(ticket!==epoch.current)return;
   setOracleAdded(result.added);
   const updated=await api(base);
   if(ticket!==epoch.current)return;
   setSaved(updated);setPhase('work');onWorking?.(true);
   if(result.refreshed)onSaved();
  }catch(e){if(ticket===epoch.current){setError((e as Error).message);setPhase('work');}}
  finally{guard.current=false;}
 }
 async function generate(){if(guard.current)return;guard.current=true;setError('');const ticket=epoch.current;try{
  if(pending.current){await persist({});return;}
  setPhase('generating');const p=await api(base+'/preview','POST',{facts:[],universal:true});if(ticket!==epoch.current)return;
  if(saved?.total||p.counts.existing||p.counts.review||p.retained_historical_ids?.length){setPreview(p);setPhase('review');}else await persist(p);
 }catch(e){if(ticket===epoch.current){setError((e as Error).message);setPhase(saved?.total?'work':'start');onWorking?.(!!saved?.total)}}finally{guard.current=false}}
 async function confirmUpdate(){if(!preview||guard.current)return;guard.current=true;setError('');try{await persist(preview)}catch(e){setError((e as Error).message);setPhase('review')}finally{guard.current=false}}
 function view(){setPhase('work');onWorking?.(true);onSaved();}
 const sourceBacked=!!vehicle.dismantling_v3?.unified_catalogue;
 const planSources=saved?.plan_sources;
 const oracleBacked=!!vehicle.dismantling_v3?.oracle_vehicle_identity;
 const recoverable=oracleBacked||(!sourceBacked&&!!vehicle.vin);
 const canRefresh=recoverable&&!vehicle.archived&&can('dismantling.manage')&&can('vehicles.edit')&&can('catalog.view');
 const addedItems:Row[]=lastUpdate?.added_items||[];
 const counts={positions:saved?.total||0,categories:new Set((saved?.items||[]).map((r:Row)=>r.category)).size,review:(saved?.items||[]).filter((r:Row)=>['unknown','possible'].includes(r.applicability)).length};
 const busy=['loading','generating','saving'].includes(phase);
 return <section className={'universal-generator dv2-'+phase} aria-label="Формування каталогу">
 {error&&<p role="alert">{error}</p>}
 {phase==='start'&&<div className="dv2-start"><CarFront size={72} aria-hidden="true"/><div><h2>{vehicle.manufacturer} {vehicle.model} · {vehicle.year}</h2><p>Сформуйте перелік запчастин для розбору автомобіля</p><p>{[vehicle.engine,vehicle.fuel_type,vehicle.transmission,vehicle.drive_type].filter(Boolean).join(' · ')}</p><small>{vehicle.dismantling_v3?.global_selection?'Каталожну модифікацію збережено; застосовність деталей потребує перевірки.':vehicle.dismantling_v3?.oracle_vehicle_identity?'Модифікацію збережено в довіднику. Доступний базовий каталог CarPot.':'Доступний базовий каталог CarPot.'}</small><button className="primary" disabled={vehicle.archived||!can('dismantling.manage')} onClick={()=>void generate()}>{pending.current?'Завершити формування':'Розібрати на запчастини'}</button></div></div>}
 {busy&&<div className="dv2-progress" role="status"><CarFront size={64} className="dv2-scanning" aria-hidden="true"/><h2>{phase==='loading'?'Відкриваємо перелік…':phase==='saving'?'Зберігаємо перелік…':'Підбираємо доступні запчастини…'}</h2><progress aria-label="Очікування відповіді"/></div>}
 {phase==='review'&&preview&&<div className="notice"><h3>Оновлення каталогу</h3><p>Нових: {preview.counts.new} · Наявних: {preview.counts.existing} · Потребують уточнення: {preview.counts.review}</p>{preview.local_catalogue?.matched>0&&<p>Локальний довідник · Відповідають автомобілю: {preview.local_catalogue.matched} · Збігаються з іншими рядками: {preview.local_catalogue.overlaps}</p>}{saved?.local_imports&&<small>В акаунті: {saved.local_imports.total} типів · {saved.local_imports.bindings} прив’язок</small>}<p>Наявні складські позиції та ручні рішення збережуться. Неоднозначні зіставлення залишаться для перевірки.</p><button className="primary" onClick={()=>void confirmUpdate()}>Підтвердити оновлення</button><button onClick={()=>{setPreview(null);setPhase(saved?.total?'work':'start')}}>Скасувати</button></div>}
 {phase==='result'&&<div className="dv2-result"><Check size={32}/><h2>{lastUpdate?.before_total>0?'Каталог оновлено':'Каталог автомобіля готовий'}</h2><p>{vehicle.manufacturer} {vehicle.model}</p><div className="dv2-summary"><span>Категорій: <b>{counts.categories}</b></span><span>Потенційних позицій: <b>{counts.positions}</b></span>{counts.review>0&&<span>Потребують уточнення: <b>{counts.review}</b></span>}</div>{lastUpdate?.before_total!=null&&<p>Було {lastUpdate.before_total} · Додано {addedItems.length} · Стало {lastUpdate.after_total}</p>}{addedItems.length>0&&<details><summary>Додані запчастини</summary><ul>{addedItems.map((item:Row)=><li key={item.id}>{[item.name,item.position,item.category,item.subcategory].filter(Boolean).join(' · ')}</li>)}</ul></details>}<small>Це перелік для перевірки, а не підтверджена фізична наявність.</small><div><button className="primary" onClick={view}>Переглянути результати</button><button onClick={view}>Налаштувати запчастини</button></div></div>}
 {phase==='work'&&<div className="dv2-catalogue-tools"><span><Check size={16}/>План запчастин збережено</span>{who?.catalogue_platform_admin===true&&planSources?.local>0&&<small>Локальний довідник: {planSources.local}</small>}{who?.catalogue_platform_admin===true&&planSources?.master>0&&<small>Позиції Master: {planSources.master}{planSources.oracle>0&&<> · Типи Oracle: {planSources.oracle}</>}</small>}{recoverable&&<button disabled={!canRefresh} onClick={()=>void refreshOracle()}><RefreshCw size={15}/>Оновити каталог</button>}{oracleAdded!==null&&<small role="status">Каталог оновлено{oracleAdded>0?` · Додано ${oracleAdded} запчастин`:''}</small>}{(!recoverable&&(!sourceBacked||saved?.master_catalogue_enabled===true))&&<button disabled={vehicle.archived||!can('dismantling.manage')} onClick={()=>void generate()}><RefreshCw size={15}/>Оновити каталог</button>}{sourceBacked&&saved?.master_catalogue_enabled!==true&&<small>План сформовано з вибраної модифікації. Доповнення від інших джерел не додаються без перевірки збігів.</small>}{saved?.generator_stale&&<small>Характеристики змінилися — перелік потребує перевірки.</small>}</div>}
 {who?.catalogue_platform_admin===true&&saved?.total>0&&<details className="dv2-sources" onToggle={e=>{if(e.currentTarget.open&&!sources)api(base+'/sources').then(setSources).catch(e=>setError(e.message))}}><summary>Джерела підбору</summary>{sources&&<><p>Унікальних позицій: {sources.total}</p>{Object.entries(sources.counts).map(([key,n])=><p key={key}>{({base:'Каталог CarPot',unknown:'Джерело не визначено',multiple_sources:'Кілька джерел'} as Record<string,string>)[key]||key}: {String(n)}</p>)}</>}</details>}
 </section>;
}
