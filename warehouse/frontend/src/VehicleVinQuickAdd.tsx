import {useCallback,useContext,useEffect,useId,useRef,useState} from 'react';
import {api,ApiError,type Row} from './api';
import {Permit,TeamIdentity,useCan} from './permissions';
import VinCataloguePicker,{fieldLabels,type Clarifications,type VinChoice,type VinSourceIdentity} from './VinCataloguePicker';
import VinDiagnostics from './VinDiagnostics';
import OracleVehiclePicker,{type OracleVehicle} from './OracleVehiclePicker';
import {ConstructionFields, type ConstructionFacts, DonorSummary, IntakeDisclosure, IntakeFeedback, ModelYearOptions, PlanReady, displacement, measurement, modificationName} from './DonorIntakePresentation';
import {IntakeStages, activeLabel, VIN_CREDITS, cataloguePlan, jobStages, readCatalogue, sleep, type PartsBondJob, type PartsBondState, type Stages} from './PartsBondIntake';
import './vin-intake.css';

export type VinDecode={
  vin:string;source:string;vehicle:Row;message:string;resolution_context:string;
  field_sources?:Row;conflicts?:Row;consistency_issues?:Row;additional?:Row;
  provider_status?:Row;provider_contributions?:Record<string,string[]>;cached?:boolean;plan_parts_identities?:VinSourceIdentity[];
  live_data_received?:boolean;cache_source?:string;partsbond?:PartsBondState|null;
  /** VIN Intelligence (issue #634): recognised | not_found | unavailable. Absent for the previous decoder. */
  intelligence?:{status:'recognised'|'not_found'|'unavailable';message:string;prefill?:{manufacturer?:string|null;model?:string|null}};
};
export type VinCatalogueCarry={vin:string;manufacturer?:string|null;model?:string|null};
type CatalogueStop={job:PartsBondJob|null;message:string;loaded:number};
const emptyClarifications:Clarifications={answers:{},reviewed:false};
const reviewable=new Set(Object.keys(fieldLabels).filter(field=>field!=='trim'));
const manualFields=['manufacturer','model','year','generation','engine','engine_code','engine_displacement_l','fuel_type','transmission','drive_type'];

export default function VehicleVinQuickAdd({mode,onBack,onCreated,onOpenExisting,saving,onSavingChange,onCatalogue}:{
  mode:'vin'|'manual';onBack:()=>void;onCreated:(row:Row)=>void;onOpenExisting:(row:Row)=>void;
  saving:boolean;onSavingChange:(saving:boolean)=>void;
  /** «Перейти в каталог»: open the catalogue tab keeping the VIN and the safely known make/model. */
  onCatalogue?:(carry:VinCatalogueCarry)=>void;
}){
  const identity=useContext(TeamIdentity);
  const can=useCan();
  const reasonId=useId();
  const [vin,setVin]=useState('');
  const [result,setResult]=useState<VinDecode|null>(null);
  const [draft,setDraft]=useState<Row>({});
  const [clarifications,setClarifications]=useState<Clarifications>(emptyClarifications);
  const [choice,setChoice]=useState<VinChoice|null>(null);
  const [checkingChoice,setCheckingChoice]=useState(false);
  const [acceptBase,setAcceptBase]=useState(false);
  const [construction,setConstruction]=useState<ConstructionFacts>({});
  const canUseMaster=identity?.construction_intake===true&&can('dismantling.manage');
  const [manualSearch,setManualSearch]=useState<string|null>(null);
  const [manualSelection,setManualSelection]=useState<OracleVehicle|null>(null);
  const requestKey=useRef<string|null>(null);
  const [error,setError]=useState('');
  const [existing,setExisting]=useState<Row|null>(null);
  const [loading,setLoading]=useState(false);
  const decodeRequest=useRef<AbortController|null>(null);
  const writing=useRef(false);
  const [stages,setStages]=useState<Stages|null>(null);
  const [catalogue,setCatalogue]=useState<PartsBondState|null>(null);
  const [wantChoice,setWantCatalogue]=useState<boolean|null>(null);
  const [stop,setStop]=useState<CatalogueStop|null>(null);
  const [buying,setBuying]=useState(false);
  const alive=useRef(true);
  const valid=/^[A-HJ-NPR-Z0-9]{17}$/.test(vin);
  const manual=mode==='manual';
  const reviewFields=[...new Set([...Object.keys(result?.conflicts||{}),...Object.keys(result?.consistency_issues||{})])].filter(field=>reviewable.has(field));

  useEffect(()=>()=>{alive.current=false;decodeRequest.current?.abort();},[]);

  const select=useCallback((value:VinChoice|null)=>{
    setChoice(value);
    setAcceptBase(false);
    setCheckingChoice(false);
  },[]);

  function setAnswer(field:string,value:string|null){
    select(null);
    setClarifications(before=>({...before,answers:{...before.answers,[field]:value}}));
  }
  function clearResult(){
    decodeRequest.current?.abort();
    setLoading(false);
    setResult(null);
    setDraft({});
    setClarifications(emptyClarifications);
    setError('');
    setExisting(null);
    setConstruction({});
    requestKey.current=null;
    setStages(null);
    setCatalogue(null);
    setStop(null);
    setWantCatalogue(null);
    select(null);
  }
  function received(decoded:VinDecode, paid:boolean){
    const known=Object.keys(decoded.vehicle||{}).length;
    setResult(decoded);
    setCatalogue(decoded.partsbond||null);
    setStages(before=>({...before,
      local:{state:'done',detail:paid?'даних не було':decoded.live_data_received?'дані знайдено':'даних немає'},
      ...(known?{vehicle:{state:'done',detail:paid?'PartsBond':decoded.source},
        characteristics:{state:'done',detail:`${known} основних${Object.keys(decoded.additional||{}).length?`, ${Object.keys(decoded.additional||{}).length} додаткових`:''}`}}:{}),
    }));
  }
  async function decode(){
    if(!valid||loading)return;
    clearResult();
    const controller=new AbortController();
    decodeRequest.current=controller;
    setLoading(true);
    setStages({local:{state:'active'}});
    try{
      const decoded=await api<VinDecode>('/vehicles/vin/decode?vin='+encodeURIComponent(vin),
        'POST',undefined,undefined,{signal:controller.signal});
      if(!controller.signal.aborted)received(decoded,false);
    }catch(e){
      if(!controller.signal.aborted){setError((e as Error).message);setStages({local:{state:'error'}});}
    }finally{
      if(!controller.signal.aborted)setLoading(false);
    }
  }
  /** The VIN answer of PartsBond for a VIN the shared catalogue does not know yet. One click, one request. */
  async function buyVin(){
    if(!valid||buying||saving)return;
    setBuying(true);
    setError('');
    setStages(before=>({...before,vehicle:{state:'active',detail:'PartsBond'},characteristics:{state:'pending'}}));
    try{
      received(await api<VinDecode>('/vehicles/vin/partsbond/decode','POST',{vin,request_key:crypto.randomUUID(),confirmed:true}),true);
    }catch(e){
      setStages(before=>({...before,vehicle:{state:'error'}}));
      let offered=false;
      try{const state=await readCatalogue(vin);setCatalogue(state);offered=!!state.vin_attempt?.can_retry;}catch{/* the message below is shown */}
      if(!offered)setError((e as Error).message);   // a refusal is shown once, next to «Повторити запит»
    }finally{
      setBuying(false);
    }
  }

  const characteristicsOf=(decoded:VinDecode|null):Row=>manual?draft:{
    ...decoded?.vehicle,
    ...Object.fromEntries(reviewFields.filter(key=>!(key in clarifications.answers)).map(key=>[key,null])),
    ...clarifications.answers,
    ...(clarifications.model_correction?{model:clarifications.model_correction}:{}),
  };
  const characteristics=characteristicsOf(result);
  const sourceRequired=!!result?.plan_parts_identities?.length;
  const sourceUnavailable=choice?.graph.status==='unavailable';
  const hasGraph=choice?.graph.status==='exact'||choice?.graph.status==='partial';
  const ready=(manual||result)&&(!vin||valid)&&!!String(manualSelection?.manufacturer||choice?.candidate.manufacturer||characteristics.manufacturer||'').trim()
    &&!!String(manualSelection?.model||characteristics.model||choice?.candidate.model||'').trim()&&!checkingChoice&&
    (manual?(manualSelection?.graph.status!=='unavailable'&&(canUseMaster||!!manualSelection||acceptBase)):(sourceRequired&&choice?!can('dismantling.manage')||hasGraph:!sourceUnavailable&&(canUseMaster||hasGraph||acceptBase)));
  // Explains the existing `ready` rule only; it never changes when adding is allowed.
  const hasMake=!!String(manualSelection?.manufacturer||choice?.candidate.manufacturer||characteristics.manufacturer||'').trim(),
    hasModel=!!String(manualSelection?.model||characteristics.model||choice?.candidate.model||'').trim();
  const blockedReason=saving||ready?'':vin&&!valid?'VIN має містити 17 символів без I, O, Q.':!manual&&!result?(vin?'Натисніть «Визначити автомобіль», щоб перевірити VIN.':'Введіть VIN із 17 символів і визначте автомобіль.')
    :checkingChoice?'Перевіряємо вибір каталогу…':!hasMake||!hasModel?'Вкажіть марку та модель автомобіля.':'Підтвердьте характеристики та спосіб формування каталогу вище.';

  const plan=cataloguePlan(catalogue,choice?.candidate.source_modification_id);
  // A missing catalogue is fetched unless the person unticks it; completing a saved one is their explicit choice.
  const wantCatalogue=wantChoice??plan.action==='fetch';
  // Characteristics from any source are not the factory data: the paid account is offered PartsBond until its own VIN answer is saved.
  const offerVin=!manual&&!!result&&!!catalogue?.paid_allowed&&!catalogue.saved.vin;

  /** Start or continue the shared catalogue walk and follow its real progress. True when the package is ready. */
  async function loadCatalogue(partial:boolean){
    if(!result)return false;
    setStages(before=>({...before,catalogue:{state:'active',detail:partial?'з уже збережених вузлів':''}}));
    let state=await api<PartsBondState>('/vehicles/vin/partsbond/epc','POST',{vin,
      // the CRM budget is the limit; the estimate is shown to the person, it never stops a load half way by itself
      max_credits:partial?0:Math.min(5000,catalogue?.budget?.available_credits??plan.credits),allow_partial:partial});
    let job=state.job, misses=0;
    while(job&&['queued','running','building'].includes(job.status)){
      if(!alive.current)return false;
      const current=job;
      setStages(before=>jobStages(current,before||{}));
      await sleep(1500);
      try{state=await readCatalogue(vin);job=state.job;misses=0;}
      catch(e){
        if(++misses>=4){setStop({job,message:'Немає зв’язку із сервером. Обробка триває на сервері, отримані дані збережено. Повторіть пізніше.',loaded:0});return false;}
      }
    }
    setCatalogue(state);
    const last=job;
    setStages(before=>jobStages(last,before||{}));
    if(job?.status==='ready')return true;
    setStop({job,message:job?.message||'Обробку каталогу зупинено. Отримані дані збережено.',loaded:state.saved.nodes_loaded});
    return false;
  }
  /** A new package can change the catalogue version the preview promised; read it again before saving. */
  async function refreshedGraph(){
    if(!result||!choice)return null;
    const graph=await api<{source_snapshot_sha:string|null}>('/vehicles/vin/resolution-graph','GET',undefined,undefined,{headers:{
      'X-Vin-Context':result.resolution_context,'X-Vin-Clarifications':encodeURIComponent(JSON.stringify(clarifications)),'X-Vin-Choice':choice.candidate.choice}});
    return graph.source_snapshot_sha;
  }

  async function create(how:'normal'|'partial'|'skip'='normal'){
    if(!ready||writing.current)return;
    if(!valuesFor(result))return;
    writing.current=true;
    onSavingChange(true);
    setError('');
    setExisting(null);
    setStop(null);
    const fetchCatalogue=!manual&&!!result&&(how==='partial'||how==='normal'&&(plan.action==='build'||wantCatalogue&&(plan.action==='fetch'||plan.action==='complete')));
    let values=valuesFor(result) as Row;
    try{
      if(fetchCatalogue){
        if(!await loadCatalogue(how==='partial'))return;
        if(choice){
          const sha=await refreshedGraph();
          if(sha&&values.vin_resolution)(values.vin_resolution as Row).graph_sha=sha;
        }else{
          // A long catalogue load can outlive the signed VIN context: read the saved data again (free) and save from it.
          const fresh=await api<VinDecode>('/vehicles/vin/decode?vin='+encodeURIComponent(vin),'POST');
          setResult(fresh);setCatalogue(fresh.partsbond||null);
          values=valuesFor(fresh)||values;
        }
      }
      setStages(before=>({...before,plan:{state:'active'},save:{state:'pending'}}));
      const row=await api('/vehicles','POST',values);
      setStages(before=>({...before,plan:{state:'done'},save:{state:'done'}}));
      onCreated(row);
    }catch(e){
      const message=(e as Error).message;
      setStages(before=>before&&Object.fromEntries(Object.entries(before).map(([key,item])=>[key,item?.state==='active'?{...item,state:'error'}:item])) as Stages);
      setError(/застарів|Повторіть розпізнавання/.test(message)&&fetchCatalogue?
        message+' Каталог уже збережено: натисніть «Визначити автомобіль» ще раз — нових платних запитів не буде.':message);
      const detail=e instanceof ApiError&&e.detail&&typeof e.detail==='object'?e.detail as Row:null;
      if(e instanceof ApiError&&e.status===409&&typeof detail?.vehicle_id==='string'){
        try{
          const found=await api<Row>('/vehicles/'+encodeURIComponent(detail.vehicle_id));
          if(found.id===detail.vehicle_id&&found.vin?.trim().toUpperCase()===vin)setExisting(found);
        }catch{/* Keep the duplicate message if the donor is no longer visible. */}
      }
    }finally{
      writing.current=false;
      onSavingChange(false);
    }
  }

  /** The request body of POST /vehicles from one decoded answer; null (with a message) when the year is malformed. */
  function valuesFor(decoded:VinDecode|null):Row|null{
    const characteristics=characteristicsOf(decoded);
    const year=String(characteristics.year||'').trim();
    if(year&&!/^\d{4}$/.test(year)){
      setError('Вкажіть модельний рік чотирма цифрами.');
      return null;
    }
    requestKey.current ||= crypto.randomUUID();
    const values:Row={
      intake_request_key:requestKey.current,
      manufacturer:manualSelection?.manufacturer||choice?.candidate.manufacturer||characteristics.manufacturer,
      model:manualSelection?.model||choice?.candidate.model||characteristics.model,
      year:year?Number(year):null,status:'planned',
    };
    if(valid)values.vin=vin;
    if(canUseMaster&&Object.values(construction).some(Boolean))values.construction=construction;
    if(manual){
      values.vin_intake_mode='manual';
      if(!manualSelection)values.accept_base_catalogue=acceptBase;
      if(manualSelection){
        values.source_identity=manualSelection.identity;
        values.catalogue_graph_sha=manualSelection.graph.source_snapshot_sha;
      }
    }
    for(const field of ['generation','engine','engine_code','fuel_type','transmission','drive_type']){
      if(characteristics[field])values[field]=characteristics[field];
    }
    if(characteristics.engine_displacement_l){
      const raw=String(characteristics.engine_displacement_l).normalize('NFKC').replace(',','.');
      const amount=Number(raw.match(/^\s*(\d+(?:\.\d+)?)/)?.[1]);
      const liters=amount>=100||/(?:cc|cm3|см3)/i.test(raw)?amount/1000:amount;
      if(Number.isFinite(liters)&&liters>=0.05&&liters<=99.9)values.engine_displacement_l=Math.round(liters*10)/10;
    }
    if(!manual&&decoded?.resolution_context){
      values.vin_resolution={context:decoded.resolution_context,clarifications,accept_base_catalogue:acceptBase,
        ...(choice?{choice:choice.candidate.choice,graph_sha:choice.graph.source_snapshot_sha}:{})};
    }
    return values;
  }

  return <section className="vin-intake" aria-label={manual?'Ручне додавання автомобіля':'Додавання автомобіля за VIN'}>
    <div className="vin-content">
    <div className={!manual?'vin-actions vin-decode-row':'vin-actions'}>
      <label>{manual?'VIN (необов’язково)':'VIN'}<input aria-label="VIN" autoCapitalize="characters"
        placeholder={manual?undefined:'17 символів VIN'}
        value={vin} maxLength={17} spellCheck={false} disabled={saving} onChange={e=>{
          const value=e.target.value.trim().toUpperCase();
          setVin(value);
          requestKey.current=null;
          if(!manual)clearResult();
          else {setError('');setExisting(null)}
        }}/></label>
      {!manual&&<button className="vin-decode-button" type="button" disabled={!valid||loading||saving} onClick={()=>void decode()}>
        {loading?'Визначаємо…':'Визначити автомобіль'}
      </button>}
    </div>
    {vin&&!valid&&<IntakeFeedback>Введіть 17 символів без I, O, Q.</IntakeFeedback>}
    {stages&&(loading||buying||saving||!!stop)&&<IntakeStages stages={stages}/>}
    {manual&&<div className="vin-fields vin-manual-fields">
      {manualFields.slice(0,3).map(field=><label key={field}>{fieldLabels[field]}
        {field==='year'?<select disabled={saving} value={draft.year||''} onChange={e=>setDraft(before=>({...before,year:e.target.value}))}>
          <ModelYearOptions current={String(draft.year||'')}/>
        </select>:
        <input disabled={saving} value={draft[field]||''} maxLength={field==='year'?4:100}
          onChange={e=>{setDraft(before=>({...before,[field]:e.target.value}))}}/>}
      </label>)}
    </div>}
    {manual&&<>
      {can('catalog.view')&&can('dismantling.manage')&&<button type="button" disabled={saving||!draft.manufacturer}
        onClick={()=>{setManualSelection(null);setManualSearch(String(draft.manufacturer));}}>
        Знайти модифікацію в каталозі
      </button>}
      {manualSearch!==null&&<OracleVehiclePicker key={manualSearch} year={String(draft.year||'')}
        initialManufacturer={manualSearch} disabled={saving} onChange={setManualSelection}/>}
      <details className="vin-details"><summary>Додаткові характеристики</summary>
        <div className="vin-fields">{manualFields.slice(3).map(field=><label key={field}>{fieldLabels[field]}
          {field==='drive_type'?<select disabled={saving} value={draft[field]||''}
            onChange={e=>setDraft(before=>({...before,[field]:e.target.value}))}>
            <option value="">Невідомо</option><option>FWD</option><option>RWD</option><option>AWD</option><option>4WD</option>
          </select>:<input disabled={saving} value={draft[field]||''} maxLength={100}
            onChange={e=>setDraft(before=>({...before,[field]:e.target.value}))}/>}
        </label>)}</div>
      </details>
      {canUseMaster&&!manualSelection&&<ConstructionFields value={construction} onChange={setConstruction} disabled={saving}/>}
      {canUseMaster&&!manualSelection&&<IntakeFeedback>План розбору буде сформовано за відомими характеристиками автомобіля.</IntakeFeedback>}
      {!canUseMaster&&!manualSelection&&<label className="vin-confirm"><input type="checkbox" checked={acceptBase}
        disabled={saving} onChange={e=>setAcceptBase(e.target.checked)}/>Додати з базовим каталогом CarPot</label>}
    </>}
    {result?.intelligence&&result.intelligence.status!=='recognised'&&<IntakeFeedback kind={result.intelligence.status==='unavailable'?'error':undefined}>
      <p>{result.intelligence.message}</p>
      {result.intelligence.status==='unavailable'&&<button type="button" disabled={loading||saving} onClick={()=>void decode()}>Повторити</button>}
      {onCatalogue&&can('catalog.view')&&<button type="button" disabled={saving} onClick={()=>onCatalogue({vin,
        manufacturer:result.intelligence?.prefill?.manufacturer,model:result.intelligence?.prefill?.model})}>Перейти в каталог</button>}
    </IntakeFeedback>}
    {error&&!result&&!manual&&onCatalogue&&can('catalog.view')&&<IntakeFeedback kind="error">
      <p>Не вдалося завершити пошук автомобіля. Спробуйте повторити або виберіть автомобіль із каталогу.</p>
      <button type="button" disabled={loading||saving} onClick={()=>void decode()}>Повторити</button>
      <button type="button" disabled={saving} onClick={()=>onCatalogue({vin})}>Перейти в каталог</button>
    </IntakeFeedback>}
    {result&&!(result.intelligence&&result.intelligence.status!=='recognised')&&<>
      {!Object.keys(result.vehicle).length&&<IntakeFeedback>{result.message}</IntakeFeedback>}
      {offerVin&&<div className="vin-partsbond">
        {catalogue?.budget?.blocked_reason&&<IntakeFeedback kind="error"><p>{catalogue.budget.blocked_reason}</p></IntakeFeedback>}
        {catalogue?.vin_attempt?.can_retry?<IntakeFeedback kind="error">
          <p>{catalogue.vin_attempt.busy?'Сервіс тимчасово недоступний':
            catalogue.vin_attempt.provider_message?`PartsBond: ${catalogue.vin_attempt.provider_message}`:'Відповідь PartsBond не отримано'}</p>
          <button type="button" disabled={buying||saving||!!catalogue?.budget?.blocked_reason||!!catalogue.budget&&catalogue.budget.available_credits<VIN_CREDITS}
            onClick={()=>void buyVin()}>{buying?'Отримуємо дані…':'Повторити запит'}</button>
        </IntakeFeedback>:<IntakeFeedback>
          <p>{result.live_data_received?'Заводських даних PartsBond для цього VIN у базі CarPot немає. Отримати характеристики, комплектацію, фото та каталог запчастин':
            'У базі CarPot немає даних цього VIN. Отримати характеристики автомобіля з PartsBond'}: {VIN_CREDITS} кредитів
            {catalogue?.budget?` (доступно ${catalogue.budget.available_credits})`:''}.</p>
          <button type="button" disabled={buying||saving||!!catalogue?.budget?.blocked_reason||!!catalogue?.budget&&catalogue.budget.available_credits<VIN_CREDITS}
            onClick={()=>void buyVin()}>{buying?'Отримуємо дані…':'Отримати дані PartsBond'}</button>
        </IntakeFeedback>}
      </div>}
      <DonorSummary title={[characteristics.manufacturer,characteristics.model,characteristics.year].filter(Boolean).join(' · ')
        ||'Характеристики потребують уточнення'} facts={[
          ['Паливо', characteristics.fuel_type],
          ['Привід', characteristics.drive_type],
          ['Модифікація', choice && modificationName(choice.candidate.modification, choice.candidate.model)],
          ['Об’єм', displacement(characteristics.engine_displacement_l)],
          ['Потужність', measurement(characteristics.engine_power_kw,'кВт') || measurement(characteristics.engine_power_hp,'к.с.')],
          ['КПП', characteristics.transmission],
          ['Тип', characteristics.vehicle_type || (choice ? choice.candidate.kind==='commercial'?'Комерційний':'Легковий' : null)],
        ]}/>
      <IntakeDisclosure label="Виправити характеристики" variant="link">
        <form className="vin-fields vin-corrections" onSubmit={e=>{
          e.preventDefault();
          const form=new FormData(e.currentTarget);
          const answers={...clarifications.answers};
          for(const field of manualFields){
            const value=String(form.get(field)||'').trim()||null;
            if((value||'')!==String(characteristics[field]||'').trim()){
              answers[field]=value;
            }
          }
          select(null);
          setClarifications(before=>({...before,answers}));
        }}>
          {manualFields.map(field=><label key={field}>{fieldLabels[field]}
            {field==='year'?<select name={field} defaultValue={characteristics[field]||''} disabled={saving}>
              <ModelYearOptions current={String(characteristics[field]||'')}/>
            </select>:<input name={field} maxLength={100} defaultValue={characteristics[field]||''} disabled={saving}/>}
          </label>)}
          <button type="submit" disabled={saving}>Застосувати зміни</button>
        </form>
      </IntakeDisclosure>
      {!characteristics.manufacturer&&<IntakeFeedback>Для точного підбору запчастин доповніть характеристики автомобіля</IntakeFeedback>}
      {(characteristics.manufacturer||sourceRequired)&&can('catalog.view')&&<VinCataloguePicker
        key={JSON.stringify([result.resolution_context,clarifications.reviewed,clarifications.model_correction,
          clarifications.answers.manufacturer,clarifications.answers.model,clarifications.answers.vehicle_type])}
        context={result.resolution_context} sourceRequired={sourceRequired} clarifications={clarifications} disabled={saving}
        onAnswer={(field,value)=>setAnswer(field,value==='unknown'?null:value)} onSelect={select} onPending={setCheckingChoice}/>}
      {hasGraph&&<PlanReady counts={choice?.graph.counts} construction={canUseMaster}/>}
      {plan.text&&<div className="vin-partsbond" aria-label="Заводський каталог PartsBond">
        {plan.action==='fetch'||plan.action==='complete'?<label className="vin-confirm"><input type="checkbox" checked={wantCatalogue}
          disabled={saving} onChange={e=>setWantCatalogue(e.target.checked)}/>{plan.text}</label>:<IntakeFeedback>{plan.text}</IntakeFeedback>}
        {wantCatalogue&&plan.warning&&<IntakeFeedback>{plan.warning}</IntakeFeedback>}
      </div>}
      {stop&&<IntakeFeedback kind="error">
        <p>{stop.message}</p>
        <button type="button" disabled={saving||!ready} onClick={()=>void create('normal')}>Продовжити з місця зупинки</button>
        {!catalogue?.package&&stop.loaded>0&&<button type="button" disabled={saving||!ready} onClick={()=>void create('partial')}>
          Додати з уже отриманими вузлами ({stop.loaded})</button>}
        <button type="button" disabled={saving||!ready} onClick={()=>void create('skip')}>
          {catalogue?.package?'Додати з наявним каталогом':'Додати без каталогу PartsBond'}</button>
      </IntakeFeedback>}
      {sourceRequired&&choice&&!hasGraph&&!checkingChoice&&can('dismantling.manage')&&<IntakeFeedback>Для цієї модифікації каталог зараз недоступний. Повторіть перевірку або приберіть вибір і додайте автомобіль за характеристиками VIN.</IntakeFeedback>}
      {canUseMaster&&!(sourceRequired&&choice)&&!sourceUnavailable&&!hasGraph&&!checkingChoice&&characteristics.manufacturer&&characteristics.model&&
        <IntakeFeedback>План розбору буде сформовано за визначеними характеристиками автомобіля.</IntakeFeedback>}
      {!canUseMaster&&!(sourceRequired&&choice)&&!sourceUnavailable&&!hasGraph&&!checkingChoice&&<label className="vin-confirm"><input type="checkbox" checked={acceptBase}
        disabled={saving||checkingChoice} onChange={e=>{setAcceptBase(e.target.checked)}}/>
        Додати з базовим каталогом без підтвердженого переліку запчастин</label>}
      <IntakeDisclosure label="Усі характеристики">
        <dl>{Object.entries(result.vehicle).filter(([,value])=>value!=null&&String(value).trim()).map(([key,value])=><div key={key}>
          <dt>{fieldLabels[key]||key}</dt><dd>{String(value)}</dd>
        </div>)}
        {Object.entries(result.additional||{}).map(([key,item])=><div key={key}><dt>{item.label}</dt><dd>{item.value}</dd></div>)}</dl>
      </IntakeDisclosure>
      {identity?.catalogue_platform_admin===true&&result.provider_status&&<VinDiagnostics key={vin} vin={vin} result={result}/>}
    </>}
    {error&&<IntakeFeedback kind="error">
      <p>{error}</p>
      {existing&&<button type="button" disabled={saving} onClick={()=>onOpenExisting(existing)}>Відкрити наявний автомобіль</button>}
    </IntakeFeedback>}
    </div>
    <div className="vin-footer">
      <div className="vin-actions">
        {blockedReason&&<p className="vin-disabled-reason" id={reasonId} role="status">{blockedReason}</p>}
        <button type="button" disabled={saving} onClick={onBack}>Скасувати</button>
        <Permit permission="vehicles.create"><button className="vin-submit" type="button" disabled={saving||!ready} aria-describedby={blockedReason?reasonId:undefined}
          onClick={()=>void create()}>{saving?activeLabel(stages)||'Зберігаємо…':'Додати автомобіль'}</button></Permit>
      </div>
    </div>
  </section>;
}
