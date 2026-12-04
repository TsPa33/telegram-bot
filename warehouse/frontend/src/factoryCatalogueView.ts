import type {Row} from './api';

const SIDES:Record<string,string>={left:'ліва',right:'права'};
const POSITIONS:Record<string,string>={front:'перед',rear:'зад'};
export const placement=(r:Row)=>[POSITIONS[r.position],SIDES[r.side]].filter(Boolean).join(', ');

/** A part that fits this car comes first; other variants stay available but folded. */
export const splitParts=(parts:Row[])=>{
 const fits=(p:Row)=>p.applicability==='condition_matched'||p.applicability==='marked';
 return {fitting:parts.filter(fits),other:parts.filter(p=>!fits(p))};
};

/** Hotspots arrive as fractions of the picture, so one box fits any displayed size. */
export const box=(h:Row,width:number,height:number)=>({
 x:h.x*width,y:h.y*height,width:Math.max(h.w*width,width*.018),height:Math.max(h.h*height,height*.014)
});

export const plural=(n:number,one:string,few:string,many:string)=>{
 const a=n%100,b=n%10;
 return n.toLocaleString('uk-UA')+' '+(a>10&&a<20?many:b===1?one:b>1&&b<5?few:many);
};
