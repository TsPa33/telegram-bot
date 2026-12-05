import {useEffect,useRef,useState} from 'react';
import {Package} from 'lucide-react';
import {api,type Row} from './api';
import {ProductPhoto} from './components/inventory/ProductCard';
import {readPartReference} from './PartReference';

export type ReadPartPhotos = (id: string, revision: number) => Promise<Row[]>;
export const readPartPhotos: ReadPartPhotos = id => api('/parts/' + encodeURIComponent(id) + '/photos');
// The list API has no photos. Read the existing photo endpoint only near visible rows.
export default function SearchPartPhoto({id,name,revision=0,card=false,readPhotos=readPartPhotos}:{id:string;name:string;revision?:number;card?:boolean;readPhotos?:ReadPartPhotos}){
 const ref=useRef<HTMLSpanElement>(null),[url,setUrl]=useState(''),[failed,setFailed]=useState(false);
 useEffect(()=>{let active=true,started=false;setUrl('');setFailed(false);const observer=new IntersectionObserver(entries=>{if(started||!entries.some(e=>e.isIntersecting))return;started=true;observer.disconnect();readPhotos(id,revision).then(async rows=>{const next=rows[0]?.url||await readPartReference(id).then(r=>r?.photos[0]?.thumb||r?.schemes[0]?.thumb)||'';if(active)setUrl(next);}).catch(()=>{/* A missing/disabled photo never prevents search. */});},{rootMargin:'150px'});if(ref.current)observer.observe(ref.current);return()=>{active=false;observer.disconnect();};},[id,revision,readPhotos]);
 if(card)return <ProductPhoto src={url} observeRef={ref}/>;
 return <span ref={ref} className="ui3-photo">{url&&!failed?<img src={url} alt={name} loading="lazy" onError={()=>setFailed(true)}/>:<Package size={22} strokeWidth={1.3} aria-label="Фото відсутнє"/>}</span>;
}
