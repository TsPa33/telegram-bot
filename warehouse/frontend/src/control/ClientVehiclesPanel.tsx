import {useEffect,useState} from "react";
import {api,type Row} from "./api";
import {Feedback,Empty} from "./shared";
import {profileHref} from "./model";
import {clientWarehouse,ClientVehicleIntake,ClientCatalogueChange} from "./ClientVehicleIntake";
export function ClientVehiclesPanel({agent}:{agent:string}){
  const [q,setQ]=useState(""),[search,setSearch]=useState(""),[cursor,setCursor]=useState(""),[companies,setCompanies]=useState<Row[]>([]),[next,setNext]=useState("");
  const [client,setClient]=useState<Row|null>(null),[rows,setRows]=useState<Row[]>([]),[offset,setOffset]=useState(0),[nextOffset,setNextOffset]=useState<number|null>(null),[revision,refresh]=useState(0);
  const [busy,setBusy]=useState(false),[error,setError]=useState(""),[selected,setSelected]=useState<string[]>([]),[intake,setIntake]=useState(false);
  const [change,setChange]=useState<{vehicle:Row;kind:"modification"|"refresh"}|null>(null);
  const [plan,setPlan]=useState<Row[]|null>(null),[notice,setNotice]=useState("");
  useEffect(()=>{let active=true;const p=new URLSearchParams({q:search,kind:"client",sort:"name",limit:"20"});if(cursor)p.set("cursor",cursor);
    api("/companies?"+p).then(r=>{if(active){setCompanies(r.items||[]);setNext(r.next_cursor||"");}}).catch(e=>{if(active)setError(e.message);});return()=>{active=false;};},[search,cursor,revision]);
  const id=client?.id;
  useEffect(()=>{setRows([]);setSelected([]);setPlan(null);setNextOffset(null);if(!id)return;let active=true;setBusy(true);setError("");
    clientWarehouse(id,"vehicles.list",{offset,limit:30,archived:false}).then(async r=>{
      const vehicles:Row[]=r.items||[];
      if(!active)return;
      setRows(vehicles);setNextOffset(r.next_offset??null);
      if(vehicles.length){const coverage=await clientWarehouse(id,"vehicles.coverage",{ids:vehicles.map(v=>v.id)});
        if(active){const map=new Map<string,Row>((coverage.items||[]).map((v:Row)=>[v.id,v]));setRows(vehicles.map(v=>({...v,coverage:map.get(v.id)})));}}
    }).catch(e=>{if(active)setError(e.message);}).finally(()=>{if(active)setBusy(false);});return()=>{active=false;};},[id,offset,revision]);
  function choose(c:Row|null){setClient(c);setOffset(0);setRows([]);setSelected([]);setPlan(null);setNotice("");setError("");}
  function changed(){setIntake(false);setChange(null);refresh(n=>n+1);}
  function prepare(){const chosen=rows.filter(r=>selected.includes(r.id));const map=new Map<string,Row>();
    for(const r of chosen){const c=r.coverage;if(!c)continue;for(const catalogue of c.collection?.catalogues||[]){const item=map.get(catalogue)||{catalogue,vehicles:0,states:new Set<string>()};item.vehicles++;for(const state of c.collection?.states||[])item.states.add(state);map.set(catalogue,item);}}
    setPlan([...map.values()].map(r=>({...r,states:[...r.states]})));setNotice("Попередній відбір. Автоматичний запуск загальної черги не виконується.");
  }
  async function sync(){setBusy(true);setError("");try{await api("/data-studio/agents/"+encodeURIComponent(agent)+"/commands","POST",{type:"evidence.send",args:{}});setNotice("Передано команду синхронізації вже зібраних даних. Це не запуск парсингу.");}catch(e){setError((e as Error).message);}finally{setBusy(false);}}
  return <section className="cc-panel" aria-label="Персональні авто клієнтів">
    <div className="cc-panel-head"><h2>Персональні авто клієнтів</h2><p>VIN та контакти доступні лише в CRM. До парсера вони не передаються.</p></div>
    <div className="cc-panel-body">
      <form className="ds-row" onSubmit={e=>{e.preventDefault();setCursor("");setSearch(q);}}>
        <label>Клієнт, ім’я або email <input value={q} maxLength={120} onChange={e=>setQ(e.target.value)}/></label>
        <button className="cc-button">Знайти</button>
      </form>
      <div className="ds-row"><label>Клієнт <select value={id||""} onChange={e=>choose(companies.find(c=>c.id===e.target.value)||null)}><option value="">Оберіть клієнта</option>{client&&!companies.some(c=>c.id===id)&&<option value={id}>{client.display_name}</option>}{companies.map(c=><option key={c.id} value={c.id}>{c.display_name} · {c.owner_name||""} · {c.owner_email||""}</option>)}</select></label>
        {cursor&&<button type="button" onClick={()=>setCursor("")}>Перша сторінка</button>}{next&&<button type="button" onClick={()=>setCursor(next)}>Наступні клієнти</button>}</div>
      <Feedback error={error} loading={busy}/>
      {client&&<><div className="cc-actions"><a className="cc-button" href={profileHref(client.id,"garage")}>Гараж клієнта</a><button className="cc-primary" disabled={busy} onClick={()=>setIntake(true)}>Додати автомобіль</button><button disabled={busy} onClick={()=>refresh(n=>n+1)}>Оновити</button></div>
        {rows.length?<div className="cc-table-panel ds-scroll"><table><thead><tr><th>Вибір</th><th>Автомобіль / VIN</th><th>Модифікація</th><th>Позиції</th><th>OEM підтверджені / кандидати</th><th>Пропозиції / з ціною</th><th>Покриття</th><th>Дії</th></tr></thead><tbody>{rows.map(r=><tr key={r.id}><td><input type="checkbox" aria-label={"Вибрати "+r.manufacturer+" "+r.model} checked={selected.includes(r.id)} onChange={e=>{setSelected(old=>e.target.checked?[...old,r.id]:old.filter(v=>v!==r.id));setPlan(null);}}/></td><td>{r.manufacturer} {r.model} {r.year||""}<small>{r.vin||"VIN не вказано"}</small></td><td>{r.coverage?.modification||r.engine||"—"}</td><td>{r.coverage?.positions??"—"}</td><td>{r.coverage?.oem_confirmed??"—"} / {r.coverage?.oem_candidates??"—"}</td><td>{r.coverage?.market_offers??"—"} / {r.coverage?.market_priced??"—"}</td><td>{r.coverage?.complete?"Готово":r.coverage?.reasons?.join("; ")||"Недостатньо даних"}</td><td><button onClick={()=>setChange({vehicle:r,kind:"modification"})}>Модифікація</button><button onClick={()=>setChange({vehicle:r,kind:"refresh"})}>Оновити каталог</button></td></tr>)}</tbody></table></div>:!busy&&<Empty title="Автомобілів немає"/>}
        <div className="cc-actions">{offset>0&&<button disabled={busy} onClick={()=>setOffset(Math.max(0,offset-30))}>Назад</button>}{nextOffset!==null&&<button disabled={busy} onClick={()=>setOffset(nextOffset)}>Далі</button>}<button disabled={!rows.length||busy} onClick={()=>{setSelected(rows.map(r=>r.id));setPlan(null);}}>Вибрати всі на сторінці</button><button disabled={!selected.length||busy} onClick={prepare}>Підготувати відбір каталогів ({selected.length})</button></div>
        {plan&&<div className="cc-operation-preview"><h3>Відібрані наявні каталоги ({plan.length})</h3>{plan.map(r=><p key={r.catalogue}>{r.catalogue} · авто {r.vehicles} · {r.states.join(", ")}</p>)}{!plan.length&&<p>Немає підтверджених зв’язків із зібраними каталогами. Необхідно уточнити каталог джерела.</p>}<p>Цільовий запуск окремих каталогів потребує підтримки агента. Загальна черга не запускається.</p><button type="button" disabled={busy} onClick={()=>void sync()}>Синхронізувати наявні дані</button></div>}
      </>}
      {notice&&<p role="status">{notice}</p>}
    </div>
    {client&&intake&&<ClientVehicleIntake key={client.id} id={client.id} onClose={()=>setIntake(false)} onCreated={changed}/>}
    {client&&change&&<ClientCatalogueChange id={client.id} vehicle={change.vehicle} kind={change.kind} onClose={()=>setChange(null)} onSaved={changed}/>}
  </section>;
}
