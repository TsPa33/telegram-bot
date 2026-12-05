import {useEffect,useState} from 'react';
import {Box,ChevronLeft,ChevronRight,Maximize2} from 'lucide-react';
import {Modal} from './components';
import {api,money,type Row} from './api';
import './part-reference.css';

export type ReferenceScheme={url:string;thumb:string;number:string;points:[number,number][]};
export type PartReference={oem:string;source:string;observed:string;photos:{url:string;thumb:string}[];schemes:ReferenceScheme[];
 price:{confirmed:boolean;amount?:string;currency?:string|null}|null;attributes:{label:string;value:string}[]};

// Visible cards ask for their references together; the answer is shared catalogue data, not data of the part.
let waiting=new Map<string,((value:PartReference|null)=>void)[]>(),timer=0;
function flush(){
 const batch=waiting;waiting=new Map();timer=0;
 const ids=[...batch.keys()];
 for(let i=0;i<ids.length;i+=50){
  const group=ids.slice(i,i+50);
  api<Record<string,PartReference>>('/parts-reference?ids='+group.join(','))
   .then(found=>group.forEach(id=>batch.get(id)!.forEach(done=>done(found[id]??null))))
   .catch(()=>group.forEach(id=>batch.get(id)!.forEach(done=>done(null))));
 }
}
export function readPartReference(id:string):Promise<PartReference|null>{
 return new Promise(done=>{
  waiting.set(id,[...(waiting.get(id)||[]),done]);
  if(!timer)timer=window.setTimeout(flush,40);
 });
}
export const hasImages=(reference?:PartReference|null)=>!!reference&&reference.photos.length+reference.schemes.length>0;
export function usePartReference(part?:Row|null){
 const [value,setValue]=useState<{id:string;data:PartReference|null}|null>(null);
 const id=part?.id&&!part.catalogue_only&&part.oem_number?String(part.id):'';
 useEffect(()=>{
  if(!id)return;
  let active=true;
  void readPartReference(id).then(data=>{if(active)setValue({id,data});});
  return()=>{active=false;};
 },[id,part?.oem_number]);
 return value&&value.id===id?value.data:null;
}

/** Own photo, then a photo of an analogue, then a piece of the factory diagram, then the icon of the category. */
export function PartThumb({own,reference,icon}:{own?:string|null;reference?:PartReference|null;icon?:React.ReactNode}){
 const [failed,setFailed]=useState<string[]>([]),[retried,setRetried]=useState<string[]>([]);
 const base=[own,reference?.photos[0]?.thumb,reference?.schemes[0]?.thumb].find(url=>url&&!failed.includes(url));
 // A busy server may refuse one picture of a long list: it is asked once more before the next picture is used.
 const src=base&&retried.includes(base)?base+'?again=1':base;
 const miss=()=>{if(!base)return;if(retried.includes(base))setFailed(old=>[...old,base]);else window.setTimeout(()=>setRetried(old=>[...old,base]),1500);};
 const kind=!base?'none':base===own?'own':base===reference?.photos[0]?.thumb?'reference':'scheme';
 return <span className="part-thumb" data-kind={kind} title={{own:undefined,none:undefined,reference:'Фото аналога',scheme:'Фрагмент заводської схеми'}[kind]}>
  {src?<img src={src} alt="" loading="lazy" decoding="async" onError={miss}/>:icon??<Box size={18}/>}
 </span>;
}

/** A factory diagram. The numbers of the part are ringed; `focus` keeps the first of them in the middle of a low frame. */
function Scheme({scheme,name,focus=false}:{scheme:ReferenceScheme;name:string;focus?:boolean}){
 const [ratio,setRatio]=useState(1.46);
 const style=focus?{top:`clamp(min(0px, var(--frame) - ${100*ratio}cqw), calc(var(--frame) / 2 - ${100*ratio*scheme.points[0][1]}cqw), 0px)`}:undefined;
 return <span className={focus?'reference-scheme is-focused':'reference-scheme'} style={style}>
  <img src={scheme.url} alt={`${name}, заводська схема, позиція ${scheme.number}`} decoding="async" onLoad={e=>setRatio(e.currentTarget.naturalHeight/e.currentTarget.naturalWidth)}/>
  {scheme.points.map(([x,y])=><i key={x+':'+y} style={{left:x*100+'%',top:y*100+'%'}}/>)}
 </span>;
}

/** Pictures of an analogue first, then the factory diagrams with the position of the part. */
export function ReferenceGallery({reference,name}:{reference:PartReference;name:string}){
 const [index,setIndex]=useState(0),[open,setOpen]=useState(false);
 const slides=[...reference.photos.map(photo=>({photo,scheme:null})),...reference.schemes.map(scheme=>({photo:null,scheme}))];
 const key=slides[0]?.photo?.url||slides[0]?.scheme?.url;
 useEffect(()=>{setIndex(0);setOpen(false);},[reference.oem,key]);
 const current=slides[Math.min(index,slides.length-1)];
 if(!current)return null;
 const {photo,scheme}=current;
 const step=(by:number)=>setIndex(i=>(i+by+slides.length)%slides.length);
 const arrows=slides.length>1&&<div className="reference-photo-nav">
  <button type="button" aria-label="Попереднє зображення" onClick={()=>step(-1)}><ChevronLeft size={16}/></button>
  <span>{index+1} / {slides.length}</span>
  <button type="button" aria-label="Наступне зображення" onClick={()=>step(1)}><ChevronRight size={16}/></button>
 </div>;
 const several=!!scheme&&scheme.number.includes(',');
 const text=photo?`Фото аналога для OEM ${reference.oem}, не фото цієї деталі`
  :reference.oem?`Заводська схема. Номер деталі на ній: ${scheme!.number}`
  :`Заводська схема вузла. ${several?'Можливі позиції':'Можлива позиція'}: ${scheme!.number}`;
 return <figure className="reference-photo" data-kind={photo?'analogue':'scheme'}>
  <button type="button" className="reference-photo-open" aria-label={'Збільшити зображення: '+name} onClick={()=>setOpen(true)}>
   {photo?<img src={photo.url} alt={name+', фото аналога'} decoding="async"/>:<Scheme scheme={scheme!} name={name} focus/>}
   <span className="reference-photo-kind">{photo?'Фото аналога':'Заводська схема'}</span><Maximize2 size={15} aria-hidden="true"/>
  </button>
  {arrows}
  <figcaption>{text}</figcaption>
  {open&&<Modal title={name} className="reference-photo-dialog" onClose={()=>setOpen(false)}>
   {photo?<img src={photo.url} alt={name+', фото аналога'}/>:<Scheme scheme={scheme!} name={name}/>}{arrows}
   <p>{photo?`Фото аналога для OEM ${reference.oem}. Оригінальна деталь, її стан і комплектність можуть відрізнятися.`:text+'.'}</p>
  </Modal>}
 </figure>;
}

/** The amount is shown only when the kind and the currency of the price are confirmed. */
export function CataloguePrice({reference}:{reference?:PartReference|null}){
 const price=reference?.price;
 if(!price)return <span className="part-price-empty">Немає в каталозі</span>;
 if(!price.confirmed||!price.amount||!price.currency)return <span className="part-price-empty">Уточнюється</span>;
 return <><strong>{money(price.amount,price.currency)}</strong><small>Ціна нової оригінальної деталі в Китаї, каталог PartsBond</small></>;
}

export function PartPrices({reference,market,own}:{reference?:PartReference|null;market:React.ReactNode;own:React.ReactNode}){
 return <dl className="part-prices" aria-label="Ціни деталі">
  <div><dt>Нова, за каталогом</dt><dd><CataloguePrice reference={reference}/></dd></div>
  <div><dt>Вживана, ринок</dt><dd>{market}</dd></div>
  <div><dt>Моя ціна</dt><dd>{own}</dd></div>
 </dl>;
}

export function ReferenceAttributes({reference}:{reference?:PartReference|null}){
 if(!reference?.attributes.length)return null;
 return <details className="reference-attributes"><summary>Дані каталогу</summary><dl>{reference.attributes.map(a=><div key={a.label}><dt>{a.label}</dt><dd>{a.value}</dd></div>)}</dl></details>;
}
