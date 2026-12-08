import {createContext,useContext,useEffect,useId,useLayoutEffect,useRef,useState,type KeyboardEvent,type ReactNode} from 'react';
import {Sun,Moon,Palette,ChevronDown,Check} from 'lucide-react';
import './theme-switch.css';
// Appearance = two independent preferences, both kept in the existing browser storage keys:
// mode (Day/Night) in warehouse.theme and palette family in warehouse.nightStyle.
// The second key keeps its historical name for compatibility; it now applies to Day and Night.
export const themeKey='warehouse.theme';
export const nightStyleKey='warehouse.nightStyle';
export type NightStyle='forest'|'gold'|'onyx';
export type ThemeFamily=NightStyle;
export type AppearanceMode='light'|'dark';
export const nightStyles=[{value:'onyx',label:'Onyx',description:'Нейтральний графіт'},{value:'gold',label:'Midnight Gold',description:'Темно-синій і світлий шампань'},{value:'forest',label:'Forest Slate',description:'Сланцево-зелений і смарагдовий'}] as const;
export const themeFamilies=nightStyles;
export function savedTheme(): 'light'|'dark'|null{try{const t=localStorage.getItem(themeKey);return t==='light'||t==='dark'?t:null;}catch{return null;}}
export function savedNightStyle():NightStyle{try{const v=localStorage.getItem(nightStyleKey);return v==='gold'||v==='onyx'?v:'forest';}catch{return 'forest';}}
export function systemTheme(){return matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light';}
/** Family for a browser that never stored one. Keeps the previous look: Day was the neutral palette (Onyx), Night defaulted to Forest Slate. */
export function initialFamily(mode:AppearanceMode):NightStyle{let stored:string|null=null;try{stored=localStorage.getItem(nightStyleKey);}catch{/* blocked storage */}return stored===null?(mode==='dark'?'forest':'onyx'):savedNightStyle();}
export function applyAppearance(mode:AppearanceMode,family:NightStyle){const root=document.documentElement;root.dataset.theme=mode;root.dataset.nightStyle=family;root.style.colorScheme=mode;}
const Theme=createContext({theme:'light' as AppearanceMode,setTheme:(_t:AppearanceMode)=>{},nightStyle:'forest' as NightStyle,setNightStyle:(_s:NightStyle)=>{}});
export const useAppearance=()=>useContext(Theme);
export function ThemeProvider({children}:{children:ReactNode}){
 const [theme,set]=useState<AppearanceMode>(()=>savedTheme()||systemTheme());
 const [nightStyle,setStyle]=useState<NightStyle>(()=>initialFamily(savedTheme()||systemTheme()));
 // Persist a resolved default once, so later Day/Night changes can never swap the family.
 useEffect(()=>{try{if(localStorage.getItem(nightStyleKey)===null)localStorage.setItem(nightStyleKey,nightStyle);}catch{/* blocked storage */}},[]);
 useEffect(()=>{applyAppearance(theme,nightStyle);},[theme,nightStyle]);
 useEffect(()=>{const media=matchMedia('(prefers-color-scheme: dark)'),system=()=>{if(!savedTheme())set(systemTheme());},storage=(e:StorageEvent)=>{if(e.key===themeKey||e.key===null)set(savedTheme()||systemTheme());if(e.key===nightStyleKey||e.key===null)setStyle(savedNightStyle());};media.addEventListener('change',system);window.addEventListener('storage',storage);return()=>{media.removeEventListener('change',system);window.removeEventListener('storage',storage);};},[]);
 return <Theme.Provider value={{theme,nightStyle,
  setNightStyle:v=>{applyAppearance(theme,v);setStyle(v);try{localStorage.setItem(nightStyleKey,v);}catch{/* blocked storage */}},
  setTheme:t=>{applyAppearance(t,nightStyle);set(t);try{localStorage.setItem(themeKey,t);}catch{/* blocked storage */}}}}>{children}</Theme.Provider>;
}
const modes=[{value:'light',label:'День',Icon:Sun},{value:'dark',label:'Ніч',Icon:Moon}] as const;
export const familyLabel=(value:NightStyle)=>nightStyles.find(p=>p.value===value)?.label||'Forest Slate';
function FamilySwatch({value}:{value:NightStyle}){return <span className="appearance-swatch" data-family={value} aria-hidden="true"><i/><i/><i/></span>;}

/** Palette family listbox: themed popover, arrow keys, Home/End, Enter/Space, Escape and focus return. */
function ThemeFamilyPicker({value,onChange}:{value:NightStyle;onChange:(v:NightStyle)=>void}){
 const [open,setOpen]=useState(false),[active,setActive]=useState(0),[place,setPlace]=useState<{top:number;right:number}|null>(null);
 const id=useId(),trigger=useRef<HTMLButtonElement>(null),list=useRef<HTMLUListElement>(null),root=useRef<HTMLDivElement>(null);
 const current=nightStyles.findIndex(p=>p.value===value);
 // Right-aligned to the trigger, but never past the left edge (list min-width 244px, CSS caps it at 100vw - 16px).
 const position=()=>{const r=trigger.current?.getBoundingClientRect();if(r)setPlace({top:Math.round(r.bottom+6),right:Math.max(8,Math.round(Math.min(window.innerWidth-r.right,window.innerWidth-8-244)))});};
 const show=(index=current)=>{setActive(index<0?0:index);position();setOpen(true);};
 const close=(focus=true)=>{setOpen(false);if(focus)trigger.current?.focus();};
 const choose=(index:number)=>{const next=nightStyles[index];if(next)onChange(next.value);close();};
 useLayoutEffect(()=>{if(open)list.current?.focus();},[open]);
 useEffect(()=>{if(!open)return;const outside=(e:PointerEvent)=>{if(!root.current?.contains(e.target as Node))close(false);};const moved=()=>position();
  document.addEventListener('pointerdown',outside);window.addEventListener('resize',moved);window.addEventListener('scroll',moved,true);
  return()=>{document.removeEventListener('pointerdown',outside);window.removeEventListener('resize',moved);window.removeEventListener('scroll',moved,true);};},[open]);
 const onListKey=(e:KeyboardEvent)=>{const last=nightStyles.length-1;
  if(e.key==='ArrowDown'){e.preventDefault();setActive(i=>Math.min(last,i+1));}
  else if(e.key==='ArrowUp'){e.preventDefault();setActive(i=>Math.max(0,i-1));}
  else if(e.key==='Home'){e.preventDefault();setActive(0);}
  else if(e.key==='End'){e.preventDefault();setActive(last);}
  else if(e.key==='Enter'||e.key===' '){e.preventDefault();choose(active);}
  else if(e.key==='Escape'){e.preventDefault();e.stopPropagation();close();}
  else if(e.key==='Tab')close(false);};
 const onTriggerKey=(e:KeyboardEvent)=>{if(e.key==='ArrowDown'||e.key==='ArrowUp'){e.preventDefault();show(e.key==='ArrowUp'?nightStyles.length-1:current);}};
 return <div className="appearance-family" ref={root}>
  <button ref={trigger} type="button" className="appearance-family-trigger" data-theme-picker-trigger="" aria-haspopup="listbox" aria-expanded={open} aria-controls={id+'list'}
   aria-label={'Стиль оформлення: '+familyLabel(value)} title="Стиль оформлення" onClick={()=>open?close():show()} onKeyDown={onTriggerKey}>
   <Palette size={16} aria-hidden="true"/><FamilySwatch value={value}/><span className="appearance-family-name">{familyLabel(value)}</span><ChevronDown size={15} aria-hidden="true" className="appearance-chevron"/>
  </button>
  {open&&<ul ref={list} id={id+'list'} role="listbox" tabIndex={-1} aria-label="Стиль оформлення" aria-activedescendant={id+'opt'+active} className="appearance-family-list"
   style={place?{top:place.top,right:place.right}:undefined} onKeyDown={onListKey}>
   {nightStyles.map((p,i)=><li key={p.value} id={id+'opt'+i} role="option" aria-selected={p.value===value} data-active={i===active||undefined}
    onPointerEnter={()=>setActive(i)} onClick={()=>choose(i)}>
    <FamilySwatch value={p.value}/><span><strong>{p.label}</strong><small>{p.description}</small></span>{p.value===value&&<Check size={16} aria-hidden="true"/>}
   </li>)}
  </ul>}
 </div>;
}
/** Compact header group: Day/Night segmented control + independent palette family picker. */
export function ThemeSwitch({compact=false}:{compact?:boolean}){const {theme,setTheme,nightStyle,setNightStyle}=useContext(Theme);
 return <div className={'appearance-switch'+(compact?' appearance-compact':'')} role="group" aria-label="Оформлення">
  <div className="appearance-mode" role="group" aria-label="Режим: день або ніч">{modes.map(({value,label,Icon})=><button key={value} type="button" aria-label={label} title={label} aria-pressed={theme===value} onClick={()=>setTheme(value)}><Icon size={17} aria-hidden="true"/></button>)}</div>
  <span className="appearance-divider" aria-hidden="true"/>
  <ThemeFamilyPicker value={nightStyle} onChange={setNightStyle}/>
 </div>;}
export function ThemeStylePicker(){const {theme,setTheme,nightStyle,setNightStyle}=useContext(Theme);return <section className="theme-options" aria-label="Оформлення"><h2>Оформлення</h2>
 <p className="theme-options-hint">Режим і стиль незалежні: зміна дня/ночі зберігає стиль, а зміна стилю зберігає режим.</p>
 <div className="theme-option-row" role="group" aria-label="Режим"><button type="button" aria-pressed={theme==='light'} onClick={()=>setTheme('light')}><Sun size={17} aria-hidden="true"/><strong>День</strong><small>Світла тема</small></button><button type="button" aria-pressed={theme==='dark'} onClick={()=>setTheme('dark')}><Moon size={17} aria-hidden="true"/><strong>Ніч</strong><small>Темна тема</small></button></div>
 <div className="theme-option-grid" role="group" aria-label="Стиль">{nightStyles.map(p=><button type="button" key={p.value} aria-pressed={nightStyle===p.value} onClick={()=>setNightStyle(p.value)}><span className={'theme-swatch '+p.value}/><strong>{p.label}</strong><small>{p.description}</small></button>)}</div></section>;}

/** Kept for existing imports (CRM, previews): the same compact control, no separate state. */
export function MobileThemeSwitch(){return <ThemeSwitch compact/>;}
