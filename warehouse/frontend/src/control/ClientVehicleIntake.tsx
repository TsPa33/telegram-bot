import {useEffect,useMemo,useState,useRef} from "react";
import {api,ControlApiError,type Row} from "./api";
import {ApiError,type api as WarehouseApi} from "../api";
import {IntakeTransport} from "../IntakeTransport";
import {TeamIdentity} from "../permissions";
import VehicleVinQuickAdd from "../VehicleVinQuickAdd";
import {CatalogueVehicleIntake,KnownVehiclePicker,type OracleVehicle} from "../OracleVehiclePicker";
import {Feedback,useDialog} from "./shared";

export function clientWarehouse(id:string,action:string,args:Row={},reason?:string,requestId:string=crypto.randomUUID()){
  return api("/companies/"+encodeURIComponent(id)+"/warehouse/"+action,"POST",{args,request_id:requestId,...(reason?{reason}:{})});
}
function useClientTransport(id:string){
  return useMemo(():typeof WarehouseApi => async <T=Row,>(path:string,method="GET",body?:unknown,_expected?:number,options?:{signal?:AbortSignal;headers?:Record<string,string>}):Promise<T>=>{
    if(options?.signal?.aborted)throw new Error("Запит скасовано");
    try {
    let result;
    if(path==="/vehicles"&&method==="POST"){
      const args=body as Row;
      result=await clientWarehouse(id,"vehicles.create",args,"Додавання автомобіля через CRM",args.intake_request_key);
      if(result.result!=="success")throw new Error("Warehouse не підтвердив створення");
      return result.data as T;
    }
    const [pathname,query=""]=path.split("?",2);
    result=await clientWarehouse(id,"intake.call",{method,path:pathname,query,headers:options?.headers||{}});
    if(options?.signal?.aborted)throw new Error("Запит скасовано");
    return result as T;
    }catch(e){if(e instanceof ControlApiError)throw new ApiError(e.message,e.status,e.detail);throw e;}
  },[id]);
}
function useIntakeIdentity(id:string){
  const [identity,setIdentity]=useState<Row|null>(null),[error,setError]=useState("");
  useEffect(()=>{let active=true;clientWarehouse(id,"intake.identity").then(r=>{
    if(active){setIdentity({...r,role:"MANAGER"});setError("");}
  }).catch(e=>{if(active)setError(e.message);});return()=>{active=false;};},[id]);
  return {identity,error};
}
export function ClientVehicleIntake({id,onClose,onCreated}:{id:string;onClose:()=>void;onCreated:(row:Row)=>void}){
  const [mode,setMode]=useState<"vin"|"catalogue"|"manual">("vin"),[saving,setSaving]=useState(false);
  const {identity,error}=useIntakeIdentity(id),transport=useClientTransport(id);
  const dialog=useDialog(true,()=>{if(!saving)onClose();});
  return <dialog ref={dialog} className="cc-dialog vin-intake-dialog" aria-label="Додати автомобіль клієнта">
    <header><h2>Додати автомобіль · {identity?.workspace_name||"Клієнт"}</h2></header>
    <Feedback error={error} loading={!identity&&!error}/>
    {identity&&<TeamIdentity.Provider value={identity}><IntakeTransport.Provider value={transport}>
      <p>Збережені дані та каталог. Платні запити не виконуються.</p>
      <div className="vin-mode" role="group" aria-label="Спосіб додавання автомобіля">
        {(["vin","catalogue","manual"] as const).map((m,i)=><button key={m} type="button" disabled={saving} aria-pressed={mode===m} onClick={()=>setMode(m)}>{["За VIN","Із каталогу","Вручну"][i]}</button>)}
      </div>
      {mode==="catalogue"?<CatalogueVehicleIntake saving={saving} onSavingChange={setSaving} onBack={onClose} onCreated={onCreated}/>:
        <VehicleVinQuickAdd key={mode} mode={mode} saving={saving} onSavingChange={setSaving} onBack={onClose} onCreated={onCreated} onOpenExisting={onCreated}/>}
    </IntakeTransport.Provider></TeamIdentity.Provider>}
    {!identity&&<button type="button" onClick={onClose}>Закрити</button>}
  </dialog>;
}
export function ClientCatalogueChange({id,vehicle,kind,onClose,onSaved}:{id:string;vehicle:Row;kind:"modification"|"refresh";onClose:()=>void;onSaved:()=>void}){
  const {identity,error:identityError}=useIntakeIdentity(id),transport=useClientTransport(id);
  const [selected,setSelected]=useState<OracleVehicle|null>(null),[preview,setPreview]=useState<Row|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState("");
  const request=useRef<string|null>(null);
  const dialog=useDialog(true,()=>{if(!busy)onClose();});
  useEffect(()=>{setPreview(null);request.current=null;},[selected]);
  const args=()=>({id:vehicle.id,kind,...(kind==="modification"&&selected?{modification:{identity:selected.identity,manufacturer:selected.manufacturer,model:selected.model}}:{})});
  async function check(){setBusy(true);setError("");setPreview(null);request.current=null;try{setPreview(await clientWarehouse(id,"vehicles.change-preview",args()));}catch(e){setError((e as Error).message);}finally{setBusy(false);}}
  async function apply(){if(!preview?.expected||busy)return;setBusy(true);setError("");request.current||=crypto.randomUUID();try{const r=await clientWarehouse(id,kind==="modification"?"vehicles.modification":"vehicles.catalogue-refresh",{...args(),expected:preview.expected},"Підтверджене оновлення каталогу через CRM",request.current);if(r.result!=="success")throw new Error("Зміну не підтверджено");onSaved();}catch(e){setError((e as Error).message);}finally{setBusy(false);}}
  return <dialog ref={dialog} className="cc-dialog vin-intake-dialog" aria-label="Оновлення каталогу">
    <header><h2>{kind==="modification"?"Змінити модифікацію":"Оновити каталог"} · {vehicle.manufacturer} {vehicle.model}</h2></header>
    <Feedback error={identityError||error} loading={busy||(!identity&&!identityError)}/>
    {identity&&<TeamIdentity.Provider value={identity}><IntakeTransport.Provider value={transport}>
      {kind==="modification"&&<KnownVehiclePicker vehicle={vehicle} disabled={busy} onChange={setSelected}/>}
      <p>Спочатку перегляньте зміни. Складські залишки та історія зберігаються.</p>
      <button type="button" disabled={busy||(kind==="modification"&&!selected)} onClick={()=>void check()}>Переглянути зміни</button>
      {preview&&<div className="cc-operation-preview"><p>Модифікація: {preview.previous_modification||"—"} → {preview.modification||"—"}</p><p>Позиції: {preview.before?.positions??"—"} → {preview.after?.positions??"—"}</p><p>Додано: {preview.added??"—"} · Виключено: {preview.excluded??"—"}</p><p>OEM підтверджені: {preview.before?.oem_confirmed??"—"} → {preview.after?.oem_confirmed??"—"}</p>{preview.after?.modification_contradicted&&<p role="alert">Модифікація суперечить характеристикам VIN. Перевірте фізичне авто.</p>}<button type="button" className="cc-primary" disabled={busy||!!preview.after?.modification_contradicted} onClick={()=>void apply()}>Підтвердити оновлення</button></div>}
    </IntakeTransport.Provider></TeamIdentity.Provider>}
    <button type="button" disabled={busy} onClick={onClose}>Закрити</button>
  </dialog>;
}
