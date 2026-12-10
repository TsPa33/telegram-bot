import {useEffect,useState} from 'react';
import {api} from './api';
import {IntakeDisclosure, IntakeFeedback, ModelYearOptions, modificationName} from './DonorIntakePresentation';

export type Clarifications={answers:Record<string,string|null>;reviewed:boolean;model_correction?:string};
export type VinSourceIdentity={
  kind:'passenger'|'commercial'; manufacturer_id:number; model_id:number;
  source_modification_id:number; manufacturer:string; model:string;
};
type Candidate=VinSourceIdentity & {
  modification:string;
  construction_interval?:string; choice:string; matches:Record<string,string>;
};
type SourceModel=Pick<Candidate,'kind'|'manufacturer_id'|'model_id'|'model'|'construction_interval'>;
type ModelCursor={maker:string;after:number;kind:string};
type ResolutionPage={
  items:Candidate[]; models:SourceModel[]; next_after:number|null; search_complete:boolean;
  model_cursors?:ModelCursor[];
  questions:{field:string;options:string[];question?:string}[]; review:string[]; status:string; automatic:string|null; reported_modification?:string;
  intelligence?:{status:string;message:string;candidates:number;catalogue_gap:boolean};
};
type Readiness={status:string;source_snapshot_sha:string|null;counts?:{categories:number;positions:number}};
export type VinChoice={candidate:Candidate;graph:Readiness};
export const fieldLabels:Record<string,string>={
  manufacturer:'Марка',model:'Модель',year:'Модельний рік',generation:'Покоління',
  vehicle_type:'Тип транспорту',body_class:'Кузов',fuel_type:'Паливо',engine:'Двигун',
  engine_code:'Код двигуна',engine_displacement_l:'Об’єм двигуна, л',
  engine_power_kw:'Потужність, кВт',engine_power_hp:'Потужність, к.с.',
  transmission:'КПП',drive_type:'Привід',transmission_speeds:'Кількість передач',
  doors:'Кількість дверей',engine_cylinders:'Кількість циліндрів',trim:'Комплектація',
  axle_configuration:'Колісна формула',electrification:'Гібрид',
};
const readinessLabels:Record<string,string>={
  exact:'Доступні запчастини для цієї модифікації.',
  partial:'Доступний частковий план.',
  absent:'Запчастини для цієї модифікації ще недоступні. Можна вибрати базовий каталог CarPot.',
  unavailable:'Каталог запчастин тимчасово недоступний. Повторіть перевірку або додайте авто з базовим каталогом.',
  unsupported:'Для цього типу транспорту доступний довідник модифікацій і базовий каталог CarPot.',
  unverified:'Підтверджених зв’язків із запчастинами поки немає. Доступний базовий каталог CarPot.',
  identity_mismatch:'Для цієї модифікації доступний базовий каталог CarPot.',
  attributes_pending:'Дані модифікації завантажилися частково. Доступний базовий каталог CarPot.',
  identity_only:'Модифікацію можна зберегти. Підготовка плану потребує відповідного доступу.',
};
const modelKey=(row:SourceModel)=>[row.kind,row.manufacturer_id,row.model_id].join(':');

export default function VinCataloguePicker({
  context,clarifications,disabled,sourceRequired,onAnswer,onSelect,onPending,
}:{
  context:string;clarifications:Clarifications;disabled:boolean;sourceRequired:boolean;
  onAnswer:(field:string,value:string|null)=>void;
  onSelect:(value:VinChoice|null)=>void;
  onPending:(value:boolean)=>void;
}){
  const [models,setModels]=useState<SourceModel[]>([]);
  const [scope,setScope]=useState<SourceModel|null>(null);
  const [cursor,setCursor]=useState(0);
  const [modelCursors,setModelCursors]=useState<ModelCursor[]>([]);
  const [modelPage,setModelPage]=useState<{maker:string;after:number}|null>(null);
  const [retry,setRetry]=useState(0);
  const [page,setPage]=useState<ResolutionPage|null>(null);
  const [busy,setBusy]=useState(true);
  const [error,setError]=useState('');
  const [choice,setChoice]=useState<Candidate|null>(null);
  const [graph,setGraph]=useState<Readiness|null>(null);
  const [graphError,setGraphError]=useState('');
  const [graphRetry,setGraphRetry]=useState(0);
  const clarificationHeader=encodeURIComponent(JSON.stringify(clarifications));

  useEffect(()=>{
    const controller=new AbortController();
    setBusy(true);
    setPage(null);
    setError('');
    setChoice(null);
    setGraph(null);
    setGraphError('');
    onPending(true);
    const query=new URLSearchParams();
    if(scope){
      query.set('maker',scope.kind+':'+scope.manufacturer_id);
      query.set('model_id',String(scope.model_id));
      query.set('after',String(cursor));
    }else if(modelPage){
      query.set('maker',modelPage.maker);
      query.set('model_after',String(modelPage.after));
    }
    const options={signal:controller.signal,headers:{'X-Vin-Context':context,'X-Vin-Clarifications':clarificationHeader}};
    api<ResolutionPage>('/vehicles/vin/resolution?'+query, 'GET', undefined, undefined, options)
      .then(result=>{
        if(controller.signal.aborted)return;
        setPage(result);
        if(!scope)setModels(previous=>modelPage
          ?[...new Map([...previous,...result.models].map(row=>[modelKey(row),row])).values()]
          :result.models);
        if(!scope)setModelCursors(previous=>modelPage
          ?[...previous.filter(cursor=>cursor.maker!==modelPage.maker),...(result.model_cursors||[])]
          :result.model_cursors||[]);
        const automatic=result.items.find(item=>item.choice===result.automatic);
        if(automatic)setChoice(automatic);
        else onPending(false);
      })
      .catch(e=>{if(!controller.signal.aborted){setError((e as Error).message);onPending(false)}})
      .finally(()=>{if(!controller.signal.aborted)setBusy(false)});
    return ()=>controller.abort();
  },[context,clarificationHeader,scope,cursor,modelPage,retry,onPending]);

  useEffect(()=>{
    if(!choice)return;
    const controller=new AbortController();
    setGraph(null);
    setGraphError('');
    const options={signal:controller.signal,headers:{'X-Vin-Context':context,
      'X-Vin-Clarifications':clarificationHeader,'X-Vin-Choice':choice.choice}};
    api<Readiness>('/vehicles/vin/resolution-graph','GET',undefined,undefined,options)
      .then(result=>{
        if(controller.signal.aborted)return;
        setGraph(result);
        onSelect({candidate:choice,graph:result});
      })
      .catch(e=>{if(!controller.signal.aborted){
        setGraphError((e as Error).message);
        onSelect({candidate:choice,graph:{status:'unavailable',source_snapshot_sha:null}});
      }});
    return ()=>controller.abort();
  },[context,clarificationHeader,clarifications.reviewed,choice,graphRetry,onSelect]);

  function resetChoice(){
    setChoice(null);
    setGraph(null);
    setGraphError('');
    onSelect(null);
  }
  function answer(field:string,value:string|null){
    resetChoice();
    setCursor(0);
    onAnswer(field,value);
  }
  const items=page?.items||[];
  const multipleModels=new Set(items.map(modelKey)).size>1;
  const inexact=page?.reported_modification!==undefined;
  const automatic=!!choice && choice.choice===page?.automatic;
  const choices=items.map(item=>{
    const name=modificationName(item.modification,item.model);
    return {item,label:multipleModels?`${item.model} · ${name}`:name};
  });
  if(busy)return <IntakeFeedback kind="loading">Шукаємо сумісні модифікації…</IntakeFeedback>;
  if(automatic&&!graph&&!graphError)return <IntakeFeedback kind="loading">Готуємо план розбору…</IntakeFeedback>;
  const fields=<fieldset className="vin-catalogue-select" aria-label="Модифікація та план">
    <legend>Модифікація та план</legend>
    {error&&<IntakeFeedback kind="error">{error}</IntakeFeedback>}
    {(error||page?.status==='unavailable')&&<button type="button" disabled={disabled||busy}
      onClick={()=>{resetChoice();setRetry(n=>n+1)}}>Повторити пошук</button>}
    {page?.status==='manufacturer_required'&&<p role="status">Вкажіть марку для пошуку модифікацій.</p>}
    {page?.status==='unavailable'&&<IntakeFeedback kind="error">Довідник модифікацій тимчасово недоступний.</IntakeFeedback>}
    {inexact&&!choice&&<IntakeFeedback>
      <p>{page?.reported_modification?`За VIN визначено модифікацію «${page.reported_modification}», але в каталозі її поки немає.`:'Точної модифікації для цього VIN у каталозі поки немає.'}</p>
      <p>Додайте автомобіль за характеристиками VIN{items.length?' або виберіть схожу модифікацію, якщо знаєте, що вона підходить':''}. Модифікацію можна уточнити пізніше без нового VIN-запиту.</p>
    </IntakeFeedback>}
    {inexact&&choice&&<IntakeFeedback>Ви вибрали схожу модифікацію, а не визначену за VIN. Перевіряйте OEM перед продажем.</IntakeFeedback>}
    {page&&page.status!=='unavailable'&&!choice&&!inexact&&
      <IntakeFeedback>Для точного підбору запчастин доповніть характеристики автомобіля</IntakeFeedback>}
    {page?.search_complete&&!items.length&&!inexact&&<p role="status">{page.intelligence?.catalogue_gap
      ?'Автомобіль розпізнано, але точну модифікацію не знайдено в каталозі. Оберіть автомобіль у вкладці «Із каталогу» або додайте вручну.'
      :'Сумісних модифікацій не знайдено.'}</p>}
    {page?.intelligence&&items.length>1&&<p role="status">Знайдено сумісних модифікацій: {items.length}.</p>}
    {!inexact&&models.length>1&&(scope||multipleModels||!page?.search_complete||!items.length)&&<label>Модель із довідника
      <select value={scope?modelKey(scope):''} disabled={disabled||busy} onChange={e=>{
        resetChoice();
        setScope(models.find(row=>modelKey(row)===e.target.value)||null);
        setCursor(0);
      }}>
        <option value="">Моделі за характеристиками VIN</option>
        {models.map(row=><option key={modelKey(row)} value={modelKey(row)}>
          {row.model} {row.construction_interval||''} · {row.kind==='passenger'?'легкова':'комерційна'}
        </option>)}
      </select>
    </label>}
    {!scope&&modelCursors.map(cursor=><button type="button" key={cursor.maker}
      disabled={disabled||busy} onClick={()=>{resetChoice();setModelPage(cursor)}}>
      Наступні моделі · {cursor.kind==='passenger'?'легкові':'комерційні'}
    </button>)}
    {page?.questions.map(question=><label key={question.field}>{question.question||fieldLabels[question.field]||question.field}
      <select disabled={disabled||busy} value="" onChange={e=>answer(question.field,e.target.value||null)}>
        {question.field==='year'&&!question.options.length?<ModelYearOptions/>:<option value="">Уточніть характеристику</option>}
        <option value="unknown">Невідомо</option>
        {question.options.map(value=><option key={value}>{value}</option>)}
      </select>
    </label>)}
    {!!items.length&&<label>{inexact?'Схожі модифікації':'Доступні модифікації'}
      <select value={choice?.choice||''} disabled={disabled||busy} onChange={e=>{
        const picked=items.find(item=>item.choice===e.target.value)||null;
        if(picked?.choice===choice?.choice)return;
        resetChoice();
        if(picked)onPending(true);
        setChoice(picked);
      }}>
        <option value="">{inexact?'Без модифікації — за характеристиками VIN':'Оберіть модифікацію автомобіля'}</option>
        {choices.map(({item,label})=><option key={item.choice} value={item.choice} title={item.modification}>
          {label}{item.construction_interval && choices.some(other=>other.item!==item&&other.label===label)
            ? ' · '+item.construction_interval.trim() : ''}
        </option>)}
      </select>
    </label>}
    {page?.next_after!=null&&scope&&<button type="button" disabled={disabled||busy} onClick={()=>{
      resetChoice();setCursor(page.next_after!);
    }}>Наступні модифікації</button>}
    {!scope&&models.length===1&&page&&!page.search_complete&&<button type="button" disabled={disabled||busy}
      onClick={()=>{resetChoice();setScope(models[0]);setCursor(0)}}>Переглянути всі модифікації моделі</button>}
    {choice&&!graph&&!graphError&&<IntakeFeedback kind="loading">Перевіряємо доступність запчастин…</IntakeFeedback>}
    {graph&&graph.status!=='exact'&&<p role="status">{sourceRequired && !graph.source_snapshot_sha && graph.status!=='identity_only'
      ? (graph.status==='unavailable' ? 'Каталог запчастин тимчасово недоступний.' : 'Каталог запчастин для цієї модифікації недоступний.')
      : readinessLabels[graph.status]||readinessLabels.unavailable}</p>}
    {graph?.status==='unavailable'&&<button type="button" disabled={disabled}
      onClick={()=>{onSelect(null);onPending(true);setGraphRetry(n=>n+1)}}>Перевірити каталог ще раз</button>}
    {graphError&&<><IntakeFeedback kind="error">{graphError}</IntakeFeedback><button type="button" disabled={disabled} onClick={()=>{
      onSelect(null);onPending(true);setGraphRetry(n=>n+1);
    }}>Повторити перевірку</button></>}
  </fieldset>;
  return automatic && (graph?.status==='exact'||graph?.status==='partial')
    ? <IntakeDisclosure label="Переглянути модифікацію" variant="link">{fields}</IntakeDisclosure>
    : fields;
}
