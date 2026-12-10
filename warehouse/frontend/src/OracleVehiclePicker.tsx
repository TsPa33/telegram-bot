import {useContext, useEffect, useRef, useState} from 'react';
import {api, type Row} from './api';
import SearchSelect from './SearchSelect';
import {ConstructionFields, type ConstructionFacts, DonorSummary, IntakeDisclosure, IntakeFeedback, PlanReady, displacement, measurement, modificationName} from './DonorIntakePresentation';

import {TeamIdentity, useCan} from './permissions';

type Kind = 'passenger' | 'commercial';
type Entry = {id: number; name: string; construction_interval?: string};
type Graph = {
  status: string;
  source_snapshot_sha: string | null;
  modification?: string;
  counts?: {categories: number; positions: number};
  characteristics?: Record<string, string>;
  attributes?: {attribute_type: string; display_value: string}[];
};
export type OracleVehicle = {manufacturer: string; model: string; identity: Row; graph: Graph};
type OracleModel = {manufacturer: string; model: string; kind: Kind; manufacturer_id: number; model_id: number};
type DirectoryPage = {items: Entry[]; next_after: number | null};
export type KnownVehicle = {
  kind: Kind | null; manufacturer_id: number | null; manufacturer: string; model_id: number | null; model: string | null;
  reported: string | null; compatible: number[];
};

// Lists of the directory that were read whole; they are the same for every vehicle of the session.
const readLists = new Map<string, {until: number; items: Entry[]}>();
const LIST_MS = 30 * 60 * 1000;

function useDirectory(path: string) {
  const [view, setView] = useState({path: '', items: [] as Entry[], next: null as number | null,
    loading: false, error: false});
  const request = useRef<AbortController | null>(null);
  async function load(after = 0) {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setView(old => ({path, items: after ? old.items : [], next: after ? old.next : null, loading: true, error: false}));
    const saved = readLists.get(path);
    if (!after && saved && saved.until > Date.now()) {
      setView({path, items: saved.items, next: null, loading: false, error: false});
      return;
    }
    const entries = new Map<number, Entry>();
    let cursor: number | null = after;
    function finish(error: boolean) {
      if (controller.signal.aborted) return;
      setView(old => ({path, items: [...new Map([
        ...(after ? old.items : []), ...entries.values(),
      ].map(entry => [entry.id, entry])).values()].sort((a, b) => a.name.localeCompare(b.name) || a.id - b.id),
      next: cursor, loading: false, error}));
    }
    try {
      while (cursor !== null) {
        const page: DirectoryPage = await api<DirectoryPage>(path + '&after=' + cursor, 'GET', undefined, undefined, {signal: controller.signal});
        if (controller.signal.aborted) return;
        if (page.next_after !== null && (!Number.isSafeInteger(page.next_after) || page.next_after <= cursor)) {
          throw new Error('Invalid directory cursor');
        }
        for (const entry of page.items) entries.set(entry.id, entry);
        cursor = page.next_after;
      }
      if (!after) readLists.set(path, {until: Date.now() + LIST_MS,
        items: [...entries.values()].sort((a, b) => a.name.localeCompare(b.name) || a.id - b.id)});
      finish(false);
    } catch {
      finish(true);
    }
  }

  useEffect(() => {
    if (path) void load();
    return () => request.current?.abort();
  }, [path]);

  return view.path === path ? {...view, load} :
    {items: [], next: null, loading: !!path, error: false, load};
}

function productionPeriod(entry: Entry | null) {
  const dates = entry?.construction_interval?.trim().match(
    /^((?:(?:0?[1-9]|1[0-2])[./-])?\d{4}(?:[./]?(?:0[1-9]|1[0-2]))?)?\s*[-–—]\s*((?:(?:0?[1-9]|1[0-2])[./-])?\d{4}(?:[./]?(?:0[1-9]|1[0-2]))?)?$/,
  );
  const year = (date?: string) => Number(date?.match(/(?<!\d)(18\d{2}|19\d{2}|20\d{2}|2100)(?:[./]?[01]\d)?$/)?.[1]) || undefined;
  const start = year(dates?.[1]), end = year(dates?.[2]);
  return start && end && start > end ? {} : {start, end};
}

function inProductionYear(entry: Entry, year: string) {
  const {start, end} = productionPeriod(entry);
  return !/^\d{4}$/.test(year) || ((!start || Number(year) >= start) && (!end || Number(year) <= end));
}

function productionYears(model: Entry | null, variant: Entry | null) {
  const modelPeriod = productionPeriod(model);
  const variantPeriod = productionPeriod(variant);
  const start = variantPeriod.start ?? modelPeriod.start;
  const end = variantPeriod.end ?? modelPeriod.end;
  if (!(start || end)) return [];
  const first = Math.max(1886, start ?? 1886);
  const last = Math.min(2100, end ?? Math.max(first, new Date().getFullYear()));
  return Array.from({length: Math.max(0, last - first + 1)}, (_, index) => String(last - index));
}

function DirectorySelect({label, value, onChange, page, disabled, year, modelName, hint, wide, only}: {
  label: string; value: Entry | null; onChange: (value: Entry | null) => void;
  page: ReturnType<typeof useDirectory>; disabled: boolean; year?: string;
  modelName?: string; hint?: string; wide?: boolean; only?: number[];
}) {
  const items = page.items.filter(entry => (!year || inProductionYear(entry, year)) && (!only || only.includes(entry.id)));
  if (value && !items.some(item => item.id === value.id)) items.unshift(value);
  const names = items.map(entry => modelName ? modificationName(entry.name, modelName) : entry.name);
  const options = items.map((entry, index) => ({value: String(entry.id), label: names[index] + (entry.construction_interval &&
    (modelName === undefined || names.indexOf(names[index]) !== names.lastIndexOf(names[index]))
      ? ' · ' + entry.construction_interval.trim() : '')}));
  return <div className={'vin-directory-field'+(wide?' vin-field-wide':'')}>
    <SearchSelect label={label} value={value ? String(value.id) : ''} options={options} disabled={disabled || !items.length}
      placeholder={page.loading ? 'Завантажуємо…' : hint || 'Оберіть або введіть…'}
      onChange={id => onChange(items.find(entry => String(entry.id) === id) || null)}/>
    {page.error ? <IntakeFeedback kind="error"><p>Довідник тимчасово недоступний.</p>
      <button type="button" disabled={disabled} onClick={() => void page.load(page.next ?? 0)}>Повторити</button>
    </IntakeFeedback> : !disabled && !page.loading && !items.length && <p role="status">За цими умовами варіантів немає.</p>}
  </div>;
}

const graphMessage: Record<string, string> = {
  absent: 'Для цієї модифікації запчастин у каталозі немає.',
  unavailable: 'Каталог запчастин тимчасово недоступний.',
  unsupported: 'Каталог запчастин тимчасово недоступний.',
  identity_mismatch: 'Модифікація змінилася в каталозі. Повторіть вибір.',
  unverified: 'Не вдалося підтвердити запчастини для цієї модифікації.',
};
/** The picker of a vehicle that is already in the warehouse: everything known about it is filled in. */
export function KnownVehiclePicker({vehicle, disabled, onChange}: {
  vehicle: Row; disabled: boolean; onChange: (value: OracleVehicle | null) => void;
}) {
  const [known, setKnown] = useState<KnownVehicle | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    setKnown(null);
    api<KnownVehicle>('/vehicles/' + vehicle.id + '/modification-candidates', 'GET', undefined, undefined, {signal: controller.signal})
      .catch(() => ({kind: null, manufacturer_id: null, manufacturer: vehicle.manufacturer, model_id: null, model: null, reported: null, compatible: []}))
      .then(result => {if (!controller.signal.aborted) setKnown(result);});
    return () => controller.abort();
  }, [vehicle.id]);
  const facts = [vehicle.manufacturer, vehicle.model, vehicle.year, vehicle.fuel_type,
    vehicle.engine_displacement_l && displacement(vehicle.engine_displacement_l), vehicle.drive_type, vehicle.transmission].filter(Boolean);
  if (!known) return <IntakeFeedback kind="loading">Підбираємо модифікації за відомими характеристиками…</IntakeFeedback>;
  return <>
    <p className="vin-known-facts">Відомо: {facts.join(' · ')}</p>
    {known.reported && <IntakeFeedback>За VIN визначено «{known.reported}». Якщо точної модифікації у списку немає, вибирати не обов’язково: план уже працює.</IntakeFeedback>}
    <OracleVehiclePicker year={String(vehicle.year || '')} known={known} disabled={disabled} onChange={onChange}/>
  </>;
}

export default function OracleVehiclePicker({year, onYearChange, initialManufacturer = '', known, onChange, disabled, construction = false, onModelChange}: {
  year: string; initialManufacturer?: string; known?: KnownVehicle; onChange: (value: OracleVehicle | null) => void; disabled: boolean;
  onYearChange?: (year: string) => void;
  construction?: boolean; onModelChange?: (value: OracleModel | null) => void;
}) {
  const [kind, setKind] = useState<Kind>(known?.kind || 'passenger');
  const [maker, setMaker] = useState<Entry | null>(known?.manufacturer_id ? {id: known.manufacturer_id, name: known.manufacturer} : null);
  const [model, setModel] = useState<Entry | null>(known?.model_id && known.model ? {id: known.model_id, name: known.model} : null);
  const [allVariants, setAllVariants] = useState(false);
  const [variant, setVariant] = useState<Entry | null>(null);
  const [graph, setGraph] = useState<Graph | null>(null);
  const [attempt, setAttempt] = useState(0);
  const directory = '/vehicles/vin/source-';
  const makers = useDirectory(directory + 'manufacturer-directory?kind=' + kind + '&name=');
  const models = useDirectory(maker ? directory + 'models?kind=' + kind + '&manufacturer_id=' + maker.id : '');
  const variants = useDirectory(model ? directory + 'modifications?kind=' + kind + '&model_id=' + model.id : '');
  const compatible = known?.compatible.length && model?.id === known.model_id && !allVariants ? known.compatible : undefined;
  const yearOptions = onYearChange ? productionYears(model, variant) : [];
  const validYear = /^\d{4}$/.test(year) && Number(year) >= 1886 && Number(year) <= 2100;
  const yearMatches = !variant || (inProductionYear(variant, year) && (!model || inProductionYear(model, year)));

  const named = (known?.manufacturer || initialManufacturer).trim().toLocaleLowerCase();
  useEffect(() => {
    if (maker || !named) return;
    const found = makers.items.filter(entry => entry.name.toLocaleLowerCase() === named);
    if (found.length === 1) setMaker(found[0]);
  }, [makers.items, named]);

  useEffect(() => {
    setGraph(null);
    onChange(null);
    onModelChange?.(maker && model && !variant ? {manufacturer: maker.name, model: model.name,
      kind, manufacturer_id: maker.id, model_id: model.id} : null);
    if (!maker || !model || !variant || !yearMatches) return;
    const controller = new AbortController();
    const identity = {kind, manufacturer_id: maker.id, model_id: model.id, source_modification_id: variant.id, confirmed: true};
    const params = new URLSearchParams({kind, manufacturer_id: String(maker.id), model_id: String(model.id),
      modification_id: String(variant.id), manufacturer: maker.name, model: model.name});
    if (validYear) params.set('year', year);
    api<Graph>(directory + 'graph?' + params, 'GET', undefined, undefined, {signal: controller.signal})
      .then(result => {
        if (controller.signal.aborted) return;
        setGraph(result);
        if (result.source_snapshot_sha || construction && result.status !== 'identity_mismatch') onChange({manufacturer: maker.name, model: model.name, identity, graph: result});
      })
      .catch(() => {
        if (controller.signal.aborted) return;
        const unavailable = {status: 'unavailable', source_snapshot_sha: null};
        setGraph(unavailable);
        if (construction) onChange({manufacturer: maker.name, model: model.name, identity, graph: unavailable});
      });
    return () => controller.abort();
  }, [kind, maker, model, variant, year, yearMatches, validYear, attempt, onChange, construction, onModelChange]);

  function chooseMaker(value: Entry | null) {
    onChange(null);
    onYearChange?.('');
    setMaker(value);
    setModel(null);
    setVariant(null);
  }

  function chooseModel(value: Entry | null) {
    onChange(null);
    onYearChange?.('');
    setModel(value);
    setVariant(null);
  }

  function chooseVariant(value: Entry | null) {
    onChange(null);
    if (year && year !== 'unknown' && onYearChange && !productionYears(model, value).includes(year)) onYearChange('');
    setVariant(value);
  }

  return <>
    {onYearChange && <div className="vin-catalogue-heading"><h3>Підбір із каталогу</h3></div>}
    <div className={'vin-fields'+(onYearChange?' vin-catalogue-fields':'')}>
      <label>Тип автомобіля
        <select value={kind} disabled={disabled} onChange={e => {chooseMaker(null); setKind(e.target.value as Kind);}}>
          <option value="passenger">Легковий</option><option value="commercial">Комерційний</option>
        </select>
      </label>
      <DirectorySelect label="Марка" value={maker} onChange={chooseMaker} page={makers} disabled={disabled} modelName=""/>
      {(maker || onYearChange) && <DirectorySelect key={kind + ':' + maker?.id} label="Модель" value={model} onChange={chooseModel}
        page={models} disabled={disabled || !maker} hint={maker?undefined:'Спочатку оберіть марку'} year={year}/>}
      {onYearChange && <label className="vin-year">Рік автомобіля
        <select required value={year} disabled={disabled || !model} onChange={e => {
          onChange(null);
          onYearChange(e.target.value);
        }}>
          <option value="">{yearOptions.length ? 'Оберіть рік' : model ? 'Оберіть модифікацію' : 'Спочатку оберіть модель'}</option>
          <option value="unknown">Невідомо</option>
          {yearOptions.map(option => <option key={option} value={option}>{option}</option>)}
        </select>
      </label>}
      {(model || onYearChange) && <DirectorySelect key={kind + ':variant:' + model?.id} label="Модифікація" value={variant}
        onChange={chooseVariant} page={variants} disabled={disabled || !model} hint={model?undefined:'Спочатку оберіть модель'}
        year={year} modelName={model?.name || ''} wide={!!onYearChange} only={compatible}/>}
    </div>
    {compatible && variants.items.length > compatible.length && <IntakeFeedback>
      <p>Показано модифікації, які відповідають відомим характеристикам: {compatible.length} із {variants.items.length}.</p>
      <button type="button" disabled={disabled} onClick={() => setAllVariants(true)}>Показати всі модифікації моделі</button>
    </IntakeFeedback>}
    {!variant && construction && model && maker && validYear && <>
      <DonorSummary title={[maker.name, model.name, year].join(' · ')}
        facts={[['Тип', kind === 'commercial' ? 'Комерційний' : 'Легковий']]}/>
      <IntakeFeedback>Модифікацію можна вказати зараз або пізніше. План розбору буде сформовано за даними автомобіля.</IntakeFeedback>
    </>}
    {variant && <>
      <DonorSummary title={[maker?.name, model?.name, validYear ? year : null].filter(Boolean).join(' · ')} facts={[
        ['Паливо', graph?.characteristics?.fuel_type],
        ['Привід', graph?.characteristics?.drive_type],
        ['Модифікація', modificationName(graph?.modification || variant.name, model?.name)],
        ['Об’єм', displacement(graph?.characteristics?.engine_displacement_l)],
        ['Потужність', measurement(graph?.characteristics?.engine_power_kw,'кВт')],
        ['Тип', kind === 'commercial' ? 'Комерційний' : 'Легковий'],
      ]}/>
      {!yearMatches ? <IntakeFeedback>Оберіть модифікацію, яку випускали в указаному році.</IntakeFeedback> :
        !graph ? <IntakeFeedback kind="loading">Готуємо план розбору…</IntakeFeedback> :
        graph.source_snapshot_sha ? <PlanReady counts={graph.counts} construction={construction}/> :
        construction && ['absent', 'unsupported', 'unverified'].includes(graph.status) ?
        <IntakeFeedback>План розбору буде сформовано за характеристиками обраної модифікації.</IntakeFeedback> :
        <IntakeFeedback kind={graph.status === 'absent' ? 'note' : 'error'}>
          <p>{graphMessage[graph.status] || graphMessage.unavailable}</p>
          {graph.status !== 'absent' && <button type="button" disabled={disabled} onClick={() => setAttempt(n => n + 1)}>Повторити</button>}
        </IntakeFeedback>}
      {!!graph?.attributes?.length && <IntakeDisclosure label="Усі характеристики"><dl>
        {graph.attributes.map((item, i) => <div key={i}><dt>{item.attribute_type}</dt><dd>{item.display_value}</dd></div>)}
      </dl></IntakeDisclosure>}
    </>}
  </>;
}

export function CatalogueVehicleIntake({onCreated, onBack, saving, onSavingChange, vin, initialManufacturer}: {
  onCreated: (row: Row) => void; onBack: () => void;
  saving: boolean; onSavingChange: (saving: boolean) => void;
  /** Kept from «За VIN» → «Перейти в каталог» (issue #634). Saved only with a chosen modification. */
  vin?: string; initialManufacturer?: string | null;
}) {
  const who = useContext(TeamIdentity), can = useCan();
  const useMaster = who?.construction_intake === true && can('dismantling.manage');
  const [construction, setConstruction] = useState<ConstructionFacts>({});
  const [model, setModel] = useState<OracleModel | null>(null);
  const [year, setYear] = useState('');
  const [selected, setSelected] = useState<OracleVehicle | null>(null);
  const [error, setError] = useState('');
  const request = useRef<string | null>(null);
  const writing = useRef(false);
  const validYear = /^\d{4}$/.test(year) && Number(year) >= 1886 && Number(year) <= 2100;
  const identity = selected || (useMaster && model);
  const yearReady = validYear || (!!selected && year === 'unknown');
  const graphReady = selected?.graph.status !== 'unavailable';
  useEffect(() => {
    setConstruction({});
    request.current = null;
    setError('');
  }, [model?.kind, model?.model_id]);
  return <form className="vin-intake" aria-label="Автомобіль із каталогу" onSubmit={async e => {
    e.preventDefault();
    if (!identity || !yearReady || !graphReady || writing.current) return;
    writing.current = true;
    onSavingChange(true);
    setError('');
    request.current ||= crypto.randomUUID();
    try {
      const row = await api('/vehicles', 'POST', {
        intake_request_key: request.current, vin_intake_mode: 'catalogue',
        manufacturer: identity.manufacturer, model: identity.model, year: validYear ? Number(year) : null, status: 'planned',
        ...(vin && selected ? {vin} : {}),
        ...(selected ? {source_identity: selected.identity, catalogue_graph_sha: selected.graph.source_snapshot_sha} :
          model ? {catalogue_model: {kind: model.kind, manufacturer_id: model.manufacturer_id, model_id: model.model_id},
            ...(Object.values(construction).some(Boolean) ? {construction} : {})} : {}),
      });
      onCreated(row);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      writing.current = false;
      onSavingChange(false);
    }
  }}>
    <div className="vin-content">
      {vin && <p className="vin-carry" role="status">VIN {vin} збережено{selected ? '' : ' — оберіть модифікацію, щоб зберегти його з автомобілем'}.</p>}
      <OracleVehiclePicker year={year} onYearChange={setYear} disabled={saving} onChange={setSelected}
        initialManufacturer={initialManufacturer || ''}
        construction={useMaster} onModelChange={useMaster ? setModel : undefined}/>
      {useMaster && model && validYear && <IntakeDisclosure label="Уточнити кузов">
        <ConstructionFields key={model.kind + ':' + model.model_id} value={construction} onChange={setConstruction}
          showKind={model.kind === 'commercial'} disabled={saving}/>
      </IntakeDisclosure>}
      {error && <IntakeFeedback kind="error">{error}</IntakeFeedback>}
      {selected && !yearReady && <IntakeFeedback>Вкажіть рік цього автомобіля.</IntakeFeedback>}
    </div>
    <div className="vin-footer"><div className="vin-actions">
      <button type="button" disabled={saving} onClick={onBack}>Скасувати</button>
      <button className="vin-submit" disabled={!identity || !yearReady || !graphReady || saving}>{saving ? 'Зберігаємо…' : 'Додати автомобіль'}</button>
    </div></div>
  </form>;
}
