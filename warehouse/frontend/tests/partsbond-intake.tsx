// Isolated harness of the ordinary VIN form; every /api/v1 request is answered by the browser test (synthetic provider).
import React,{useState} from 'react';
import {createRoot} from 'react-dom/client';
import VehicleVinQuickAdd from '../src/VehicleVinQuickAdd';
import {TeamIdentity} from '../src/permissions';
import '../src/tokens.css';
import '../src/style.css';
import '../src/design-system.css';
import '../src/themes.css';
import '../src/corporate-ux-v2.css';
document.cookie='warehouse_csrf=synthetic-csrf; path=/';
const owner={id:'owner-actor',workspace_account_id:null,role:'DIRECTOR',permissions:[],construction_intake:true};   // as on staging
function Harness(){
  const [saving,setSaving]=useState(false),[created,setCreated]=useState<string|null>(null);
  return <TeamIdentity.Provider value={owner}><dialog open className="vin-intake-dialog">
    {created?<p role="status" id="created">Створено {created}</p>:
    <VehicleVinQuickAdd mode="vin" saving={saving} onSavingChange={setSaving} onBack={()=>{}} onOpenExisting={()=>{}}
      onCreated={row=>setCreated(String(row.id))}/>}
  </dialog></TeamIdentity.Provider>;
}
createRoot(document.getElementById('root')!).render(<Harness/>);
