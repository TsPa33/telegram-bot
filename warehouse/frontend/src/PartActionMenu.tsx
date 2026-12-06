import {useEffect,useId,useRef,useState} from 'react';
import {ShoppingCart,Coins,Ellipsis,ScanLine,Palette,StickyNote,ClipboardCheck,Boxes,FileText,Pencil,History,Archive,ChevronDown,ChevronRight} from 'lucide-react';
import {useCan} from './permissions';
import type {Row} from './api';
import './part-card-r1.css';
export default function PartActionMenu({part,compact=false,iconOnly=false,onSale,onPrice,onOem,onColor,onNotes,onInspection,onAction,onDetail,onPreview,onEdit,onArchive,onHistory}:{part:Row;compact?:boolean;iconOnly?:boolean;onSale:()=>void;onPrice?:()=>void;onOem:()=>void;onColor:()=>void;onNotes:()=>void;onInspection:()=>void;onAction:(type:string)=>void;onDetail:()=>void;onPreview?:()=>void;onEdit:()=>void;onArchive:()=>void;onHistory:()=>void}){
 const can=useCan(),id=useId(),menu=useRef<HTMLDivElement>(null),trigger=useRef<HTMLButtonElement>(null),stockTrigger=useRef<HTMLButtonElement>(null),[open,setOpen]=useState(false),[sub,setSub]=useState(false);
 // On a narrow screen the result list can move when focus, keyboard or
 // asynchronously loaded donor details change. Keep the open menu in the
 // viewport instead of dismissing it in response to programmatic scrolling.
 function position(){
  const button=trigger.current,m=menu.current;if(!button||!m)return;
  const r=button.getBoundingClientRect(),v=window.visualViewport,top=v?.offsetTop||0,left=v?.offsetLeft||0,height=v?.height||innerHeight,viewWidth=v?.width||innerWidth,bottom=top+height,right=left+viewWidth;
  const width=Math.min(245,Math.max(0,viewWidth-24)),narrow=innerWidth<=600;
  const anchorTop=Math.max(top+12,Math.min(r.top,bottom-12)),anchorBottom=Math.max(top+12,Math.min(r.bottom,bottom-12)),below=bottom-anchorBottom-12,above=anchorTop-top-12;
  m.style.width=width+'px';m.style.left=Math.max(left+12,Math.min(r.right-width,right-width-12))+'px';
  // Stable mobile placement: no anchor reflow while selecting a submenu.
  // Native auto popover still supplies outside-click / Escape dismissal.
  if(narrow){m.style.top='auto';m.style.bottom=(innerHeight-bottom+12)+'px';m.style.maxHeight=Math.max(0,height-24)+'px';return;}
  const useBelow=below>=Math.min(400,above);
  m.style.maxHeight=Math.max(0,Math.min(height-24,useBelow?below:above))+'px';
  m.style.top=useBelow?anchorBottom+4+'px':'auto';m.style.bottom=useBelow?'auto':innerHeight-anchorTop+4+'px';
 }
 useEffect(()=>{
  let frame=0;
  const follow=(e:Event)=>{
   if(!menu.current?.matches(':popover-open')||(e.target instanceof Node&&menu.current.contains(e.target)))return;
   if(e.type==='scroll'&&innerWidth<=600&&e.target!==window.visualViewport)return;
   cancelAnimationFrame(frame);frame=requestAnimationFrame(()=>{if(menu.current?.matches(':popover-open'))position();});
  };
  const viewport=window.visualViewport;
  window.addEventListener('scroll',follow,true);window.addEventListener('resize',follow);
  viewport?.addEventListener('resize',follow);viewport?.addEventListener('scroll',follow);
  return()=>{cancelAnimationFrame(frame);window.removeEventListener('scroll',follow,true);window.removeEventListener('resize',follow);viewport?.removeEventListener('resize',follow);viewport?.removeEventListener('scroll',follow);};
 },[]);
 function close(){const restore=menu.current?.contains(document.activeElement);menu.current?.hidePopover();if(restore)trigger.current?.focus({preventScroll:true});}
 function run(fn:()=>void){close();fn();}
 const stock=[['write_off','Списати','inventory.write_off'],['transfer','Перемістити','inventory.transfer'],['reserve','Зарезервувати','inventory.reserve'],['release','Зняти резерв','inventory.reserve'],['receipt','Додати кількість','inventory.adjust_quantity'],['correction','Змінити кількість','inventory.adjust_quantity']].filter(([, ,p])=>can(p));
 const items=[...(compact&&can('orders.create')?[{label:'Оформити замовлення',Icon:ShoppingCart,action:onSale,disabled:part.available_quantity<1||part.assortment_enabled===false}]:[]),...(onPrice&&can('parts.change_price')?[{label:'Змінити ціну',Icon:Coins,action:onPrice}]:[]),...(can('inventory.edit')&&!part.archived&&'color_name'in part?[{label:'Змінити OEM / код',Icon:ScanLine,action:onOem},{label:'Колір деталі',Icon:Palette,action:onColor}]:[]),...(can('parts.notes')?[{label:'Додати нотатку',Icon:StickyNote,action:onNotes}]:[]),...(can('parts.inspect')?[{label:'Стан і перевірка',Icon:ClipboardCheck,action:onInspection}]:[])];
 return <div className="seller-actions r1-actions">{!compact&&can('orders.create')&&<button className="secondary stock-row-sale" disabled={part.available_quantity<1||part.assortment_enabled===false} onClick={onSale}>Оформити замовлення</button>}<button data-part-actions ref={trigger} popoverTarget={id} onClick={()=>{if(document.activeElement instanceof HTMLElement&&document.activeElement.matches('[role=combobox]'))document.activeElement.blur();position();}} aria-label={`Дії ${part.name}`} aria-haspopup="menu" aria-expanded={open}>{iconOnly?<Ellipsis size={19} aria-hidden="true"/>:<>Дії <ChevronDown size={14}/></>}</button><div ref={menu} id={id} popover="auto" role="menu" aria-label={`Дії запчастини ${part.name}`} className="stock-actions-menu r1-action-menu" onToggle={e=>{const value=e.newState==='open';setOpen(value);if(!value)setSub(false);else requestAnimationFrame(()=>{if(menu.current?.matches(':popover-open')){position();if(!menu.current.contains(document.activeElement))menu.current.querySelector<HTMLButtonElement>('button:not(:disabled)')?.focus({preventScroll:true});}});}} onKeyDown={e=>{const entries=Array.from(menu.current!.querySelectorAll<HTMLButtonElement>('button[role=menuitem]:not(:disabled)')).filter(b=>b.getClientRects().length>0),index=entries.indexOf(document.activeElement as HTMLButtonElement);if(['ArrowDown','ArrowUp','Home','End'].includes(e.key)){e.preventDefault();entries[e.key==='Home'?0:e.key==='End'?entries.length-1:(index+(e.key==='ArrowDown'?1:entries.length-1))%entries.length]?.focus();}if(e.key==='Escape'){e.preventDefault();e.stopPropagation();close();}if(e.key==='ArrowRight'&&document.activeElement===stockTrigger.current){e.preventDefault();setSub(true);requestAnimationFrame(()=>menu.current?.querySelector<HTMLButtonElement>('.r1-stock-submenu button')?.focus({preventScroll:true}));}if(e.key==='ArrowLeft'&&sub){e.preventDefault();setSub(false);stockTrigger.current?.focus({preventScroll:true});}}}>
 {items.map(({label,Icon,action,...rest})=><button key={label} role="menuitem" {...rest} onClick={()=>run(action)}><Icon size={16}/><span>{label}</span></button>)}
 {!!stock.length&&<><div className="r1-menu-divider" role="separator"/><button ref={stockTrigger} role="menuitem" aria-expanded={sub} onClick={()=>setSub(v=>!v)}><Boxes size={16}/><span>Складські операції</span><ChevronRight size={14}/></button>{sub&&<div className="r1-stock-submenu" role="group" aria-label="Складські операції">{stock.map(([type,label])=><button role="menuitem" key={type} onClick={()=>run(()=>onAction(type))}>{label}</button>)}</div>}</>}
 {(items.length>0||stock.length>0)&&<div className="r1-menu-divider" role="separator"/>}{[{label:'Відкрити картку',Icon:FileText,action:onDetail,show:true},{label:'Швидкий перегляд і фото',Icon:FileText,action:onPreview,show:!!onPreview},{label:'Редагувати дані',Icon:Pencil,action:onEdit,show:can('inventory.edit')},{label:'Історія',Icon:History,action:onHistory,show:can('audit.view')},{label:'Архівувати',Icon:Archive,action:onArchive,show:can('inventory.archive')}].filter(i=>i.show).map(({label,Icon,action})=><button role="menuitem" key={label} className={label==='Архівувати'?'r1-menu-danger':undefined} onClick={()=>action&&run(action)}><Icon size={16}/><span>{label}</span></button>)}
 </div></div>;
}
