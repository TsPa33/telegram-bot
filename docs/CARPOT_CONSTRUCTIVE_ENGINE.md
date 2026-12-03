# Універсальний конструктивний рушій

Технічний профіль автомобіля → перелік деталей, які випливають із його будови. Без Oracle, Plan.parts, Aleto, VIN API, OEM, цін, БД і мережі.

```
cd warehouse/backend
python -m app.services.constructive_engine PROFILE.json OUT_DIR [--evidence EVIDENCE.json]
python -m pytest -q tests/test_constructive_engine.py tests/test_constructive_stabilization.py --noconftest
```

## Файли

| Файл | Зміст |
|---|---|
| `app/services/canonical_base.py` | `digest` і `CATEGORY_ALIASES` без залежностей |
| `app/services/master_parts_preview.py` | чинний генератор v0.2 без змін і нові `evaluate`, `place` |
| `app/services/constructive_engine.py` | перевірка профілю, генерація, повторна перевірка після джерел, CLI |
| `app/services/constructive_evidence.py` | що вважається доказом джерела |
| `app/services/constructive_profile.py` | профіль із запису модифікації, виведення фактів, план запитань |
| `app/services/constructive_compare.py` | старий алгоритм проти нового |
| `app/services/constructive_contract.py` | перегляд у `carpot.catalogue.contract.v1` і пропоноване розширення |
| `app/data/constructive/v1/types.json` | Master Catalogue: кожен запис реєстру зі статусом, причиною й одиницею обліку |
| `…/rules.json`, `conditions.json`, `facts.json` | правила з ролями, іменовані умови, словник фактів |
| `…/evidence_policy.json` | джерела, рівні, області застосовності доказів |
| `…/profile_sources.json`, `inference.json`, `questions.json` | атрибути запису → факти, факти з фактів, групи запитань |
| `…/identities.json` | усі відомі ID і тип, на який кожен веде |
| `…/constraints.json` | суперечності профілю, взаємовиключення, залежності, заміни |
| `…/assemblies.json`, `duplicate_decisions.json` | склад агрегатів за ID; рішення щодо дублікатів |
| `…/profiles/` | вісім контрольних авто з доказом кожного факту |

## Правила

* `requires`: необхідна умова. `false` виключає тип.
* `present`: достатня умова. `true` включає тип. Якщо її немає, рушій ніколи не включає тип сам.
* `placement`: місця й кількість. Якщо бракує хоча б одного факту, кількість порожня.
* `role`: `mandatory` (обов'язкова складова), `alternative` (одне з виконань), `optional` (обладнання), `design_dependent` (визначає конструкція моделі), `service_kit`, `supply_form`.
* `supply_form_of`: вузол із уже врахованих деталей. Окремої фізичної позиції не додає.
* `unit` типу: що саме рахує кількість. Наприклад, шатунний вкладиш рахується півкруглими половинами, гальмівні колодки — комплектами на вісь.
* Логіка тризначна. Невідомий факт дає «невизначено», а не «ні».

## Стани типу

| Розділ каталогу | Значення |
|---|---|
| `included` | доведено будовою (`constructive`) або підтверджено джерелом (`confirmed`) |
| `supply_forms` | форма постачання включених деталей |
| `unknown` | бракує факту або доказу; до покриття не входить |
| `excluded` | необхідна умова хибна |
| `review` | кандидат джерела суперечить іншій деталі чи іншому кандидату |

## Докази джерел

```json
{"source": "oracle", "level": "catalogue_link", "scope": "modification", "subject": {"ktype": 107555}, "record": "посилання на запис", "type_id": "…"}
```

* Підтверджує лише доказ, у якого збігається все: відоме джерело, дозволений цьому джерелу рівень, область `modification` або `vin`, той самий автомобіль у `subject`, непорожній `record`.
* Зв'язок із поколінням чи моделлю, спостереження ринку та `unverified` зберігаються поруч із типом як підтримка. Вони нічого не включають.
* Запис поза схемою відхиляється з причиною в `warnings`.
* Підтвердження модифікації не підтверджує комплектацію VIN: `confirmation.vin_configuration` лишається `not_verified`.
* Після доказів залежності й взаємовиключення перевіряються знову, доки каталог не стане узгодженим. Тип, доведений будовою, лишається; кандидат іде в `review`.

## Докази фактів

Рівні описано у `facts.json` від найсильнішого: `vehicle_record`, `manufacturer_document`, `regulation`, `reference_profile` вважаються документованими й потребують `record`. `generation_record` (інший ринок або все покоління), `owner_statement`, `model_knowledge`, `given` рахуються окремо як неперевірені. Виведений факт не сильніший за найслабшу підставу.

## Зміна даних

Правила й типи змінюються в JSON, а не в коді. Прийнятий ID не змінюється і не видаляється: запис може лише отримати `resolves_to`. Нова ознака в умові має належати рівно одній групі запитань. Після зміни запустіть тести.
