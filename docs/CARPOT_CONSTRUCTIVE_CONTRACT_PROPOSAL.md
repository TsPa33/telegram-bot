# Пропозиція: конструктивне походження в контракті каталогу

Статус: **пропозиція для Codex, не погоджена**. Чинний `carpot.catalogue.contract.v1` і Warehouse не змінено, інтеграції немає.

## Що вже працює у v1

`to_contract_v1` перетворює конструктивний каталог на payload v1. Він проходить `validate_contract` для всіх восьми контрольних авто. Це перегляд, а не шлях публікації.

* `sources` та `oem` порожні. Джерела чи номери не вигадуються.
* `source_ids` містить PRD, лише якщо Master Catalogue вже прив'язує рівно один PRD до типу.
* Невизначені типи, кандидати в `review` і форми постачання до `types` не потрапляють.
* Невідома кількість дає `quantity: null` і порожній `positions`.

## Чого v1 не вміє виразити

1. Походження «визначено будовою» не є значенням `sources`.
2. Одне поле `unverified` не показує, на чому тримається факт.
3. Причина включення текстова, машина її не перевірить.
4. Немає місця для невизначених типів і фактів, які їх уточнять.
5. `position` має лише `front` / `rear`: середня вісь вантажівки стає `unknown`.
6. Немає версій Master Catalogue і правил, тож не видно, чи каталог застарів.

## Розширення `constructive.v1`

Усі поля додаткові. `strip_extension(payload)` дає точно той самий payload v1; це перевіряє тест. `content_sha256` рахується над усім payload за чинним правилом, тому чинний `validate_contract` приймає розширений payload без змін.

| Рівень | Поле | Зміст |
|---|---|---|
| payload | `extensions` | `["constructive.v1"]` |
| payload | `constructive.engine`, `.versions`, `.catalogue_sha256` | версії рушія, Master Catalogue, правил і хеш даних |
| payload | `constructive.facts[]` | `fact`, `value`, `level`, `documented`, `record` |
| payload | `constructive.unknown_types[]` | тип, причина, `clarify`: які факти його визначать, збережені докази джерел |
| payload | `constructive.review_types[]` | кандидат і `reason.conflict`: з чим суперечить |
| payload | `constructive.supply_forms[]` | вузол і `consists_of`: ID деталей |
| payload | `constructive.unknown_facts[]` | факт і кількість типів, які він визначить |
| тип | `constructive.state`, `.origin` | `constructive` / `confirmed`; `construction` / `source` |
| тип | `constructive.reliability` | `documented`, `generation`, `unverified`, `source` за найслабшим фактом |
| тип | `constructive.reason` | `code`, `condition`, `facts[]` з очікуваним і фактичним значенням |
| тип | `constructive.role`, `.unit` | роль деталі й одиниця, яку рахує `quantity` |
| тип | `constructive.confirmation` | область підтвердження і `vin_configuration` |
| тип | `constructive.fact_evidence`, `.quantity_evidence`, `.source_evidence` | рівні фактів наявності й кількості; докази джерел |
| позиція | `constructive.place`, `.axle` | повне місце, наприклад `axle:2:L:wheel:1`, і номер осі |

Приклад типу:

```json
{
  "canonical_type_id": "…", "name_uk": "Шина", "quantity": 6, "unverified": true,
  "constructive": {"state": "constructive", "origin": "construction", "reliability": "unverified", "role": "mandatory", "unit": "piece",
    "reason": {"code": "constructive", "condition": "all", "facts": [{"fact": "kind", "expected": ["passenger", "lcv", "heavy_truck"], "actual": "heavy_truck"}]},
    "confirmation": null},
  "positions": [{"position": "rear", "side": "left", "unit": 1, "constructive": {"place": "axle:2:L:wheel:1", "axle": 2}}]
}
```

Код перегляду: `to_extended`, `strip_extension`, `validate_extension` у `app/services/constructive_contract.py`.

## Питання до Codex і власника

1. Чи ігнорує імпорт Warehouse невідомі поля на рівні payload, типу й позиції? Якщо ні, потрібна нова версія контракту.
2. Чи можна приймати на склад тип, визначений будовою, але не підтверджений джерелом? Рушій не блокує (`blocks_receiving: false`), проте це бізнес-рішення.
3. Чи показувати типи з `reliability: unverified`, і з якою позначкою?
4. Хто ставить користувачеві групи запитань: приймання Warehouse чи окремий екран VIN UX? Відповіді стають фактами рівня `owner_statement`.
5. Чи потрібен Warehouse повний список невизначених типів, чи досить `unknown_facts`?

До відповідей payload лишається у пакеті приймання і нікуди не передається.
