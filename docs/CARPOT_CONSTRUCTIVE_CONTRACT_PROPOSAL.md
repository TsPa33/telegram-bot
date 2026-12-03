# Пропозиція: конструктивний каталог у контракті Warehouse

Статус: **пропозиція для Codex, не погоджена**. Чинний `carpot.catalogue.contract.v1` і Warehouse не змінено, інтеграції немає.

Код: `app/services/constructive_contract.py`. Запропонований інтерфейс: `CARPOT_CONSTRUCTIVE_UI_PROPOSAL.md`.

## Три форми payload

| Функція | Що дає |
|---|---|
| `to_contract_v1(c)` | лише конструктивний каталог, лише поля v1 |
| `to_extended(c)` | те саме плюс необов'язкові об'єкти `constructive` |
| `to_integrated(c, packages)` | каталог, об'єднаний із канонічними ID, OEM, джерелами й позиціями довірених джерельних пакетів |

**Для інтеграції призначено `to_integrated`.** Усі три форми проходять чинний `validate_contract`. `strip_extension` прибирає розширення й лишає чистий v1.

## Як об'єднуються дані

1. OEM лишаються в того типу, до якого їх прив'язало джерело, з тим самим рівнем, прапорцями й конфліктами. До інших типів вони не переходять.
2. OEM не впливає на наявність деталі. Деталь без OEM лишається в каталозі, а OEM без доказу наявності деталь не додає.
3. Походження кожного типу названо явно:

| `constructive.origin` | Зміст | `applicability` у v1 |
|---|---|---|
| `construction` | доведено правилом за фактами авто | «Визначено конструктивно» |
| `construction_and_source` | правило й зв'язок джерела з модифікацією | слова джерела, у `evidence` додано `constructive_rule` |
| `source` | лише джерело; правило наявності не доводить | слова джерела, `constructive_rule` немає |

4. Тип із джерела, який каталог не доводить, не губиться. Він лишається в `types` як кандидат: `constructive.proven: false`, `unverified: true`, `quantity: null`.

| `constructive.state` | Зміст |
|---|---|
| `constructive`, `confirmed` | деталь є за будовою; підтверджено джерелом |
| `candidate` | джерело або ринок знає тип, наявність на цьому авто не доведена |
| `conflict` | суперечить іншій деталі, наприклад колісний болт і шпилька |
| `supply_form` | вузол із деталей у `consists_of`; окремою деталлю не рахується |
| `not_a_vehicle_part` | набір, аксесуар або система, а не деталь авто |
| `type_in_review` | сам тип Master Catalogue ще не прийнято |
| `previous_id` | старий ID, що веде на тип у `resolves_to` |

5. Місця беруться з правил, якщо кількість доведена; інакше — з джерела (`positions_from`). OEM конкретного місця переноситься лише тоді, коли йому відповідає рівно одне місце. Рядок джерела без змін зберігається в `constructive.source_row`.

`validate_integrated` перевіряє, що жоден ID чи OEM не втрачено й не додано, а payload точно випливає з каталогу й пакетів.

## Поля розширення `constructive.v1`

| Рівень | Поле | Зміст |
|---|---|---|
| payload | `extensions` | `["constructive.v1"]` |
| payload | `constructive.engine`, `.versions`, `.trust`, `.catalogue_sha256` | версії рушія, правил, довіреного реєстру й джерельних пакетів |
| payload | `constructive.sources`, `.joined`, `.counts` | використані пакети; підсумки об'єднання; кількість типів за станом |
| payload | `constructive.facts[]` | `fact`, `value`, `level`, `documented`, `layer`, `record`, `version` |
| payload | `constructive.unknown_types[]`, `.review_types[]`, `.supply_forms[]`, `.unknown_facts[]` | те, чого немає в `types`, і факти, які це визначать |
| тип | `constructive.state`, `.proven`, `.origin`, `.reliability` | описано вище; `reliability`: `documented`, `generation`, `unverified`, `source`, `not_proven` |
| тип | `constructive.decided_by` | що визначає наявність: `universal_rule`, `model_profile`, `optional_equipment`, `source_record` |
| тип | `constructive.reason` | `code`, `condition`, `facts[]` |
| тип | `constructive.role`, `.unit` | роль деталі; одиниця, яку рахує `quantity` |
| тип | `constructive.confirmation`, `.source_evidence` | область підтвердження і `vin_configuration`; докази джерел |
| тип | `constructive.fact_evidence`, `.quantity_evidence`, `.clarify` | рівні фактів наявності й кількості; факти, яких бракує |
| тип | `constructive.source_row`, `.positions_from`, `.quantity_differs` | рядок джерела без змін; звідки місця; розбіжність кількості |
| позиція | `constructive.place`, `.axle` | повне місце, наприклад `axle:2:L:wheel:1`, і номер осі |

## Чого v1 не вміє виразити

1. `position` має лише `front` / `rear`: середня вісь вантажівки стає `unknown`.
2. `unverified` одне на весь тип і не показує, на чому тримається факт.
3. `sources` не має значень для каталогу виробника й огляду. Без погодження вони передаються власними назвами.
4. Каталог описує, які деталі **має** авто за конструкцією. Фактична наявність деталі на складі чи на конкретному розібраному авто в ньому відсутня, і її не слід із нього виводити.

## Питання інтеграції для Codex

Відповіді, прийняті під час інтеграції: [CARPOT_CONSTRUCTIVE_INTEGRATION.md](CARPOT_CONSTRUCTIVE_INTEGRATION.md).

1. **Невідомі поля.** Чи ігнорує імпорт Warehouse невідомі поля на рівні payload, типу й позиції? Якщо ні, потрібна нова версія контракту.
2. **Нові значення v1.** Чи приймає Warehouse `applicability_detail.modification.status: "constructive"`, доказ `constructive_rule` і порожній `sources`?
3. **Кандидати.** Чи показувати типи з `proven: false` у списку деталей, чи лише в пошуку й окремому розділі «Можливо, є»?
4. **Приймання.** Чи дозволено приймати на склад деталь без підтвердження джерелом? Рушій нічого не блокує (`blocks_receiving: false`), рішення за власником.
5. **Факти VIN.** Де Warehouse зберігатиме відповіді про конкретне авто (`vin_facts`)? Рушій їх не зберігає, а даним клієнтів не місце в репозиторії.
6. **Оновлення.** За якою подією перебудовувати каталог: зміна фактів VIN, версії правил, реєстру чи джерельного пакета? Усі чотири версії є в payload.
