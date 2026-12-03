# Універсальний конструктивний рушій

Технічний профіль автомобіля → перелік деталей, які випливають із його будови. Без Oracle, Plan.parts, Aleto, VIN API, OEM, цін, БД і мережі.

```
cd warehouse/backend
python -m app.services.constructive_engine PROFILE.json OUT_DIR [--evidence EVIDENCE.json]
python -m pytest -q tests/test_constructive_engine.py --noconftest
```

## Файли

| Файл | Зміст |
|---|---|
| `app/services/canonical_base.py` | `digest` і `CATEGORY_ALIASES` без залежностей |
| `app/services/master_parts_preview.py` | чинний генератор v0.2 без змін і нові `evaluate`, `place` |
| `app/services/constructive_engine.py` | перевірка профілю, генерація, CLI |
| `app/services/constructive_compare.py` | старий алгоритм проти нового |
| `app/services/constructive_contract.py` | перегляд у `carpot.catalogue.contract.v1` |
| `app/data/constructive/v1/types.json` | Master Catalogue: кожен запис реєстру зі статусом і причиною |
| `…/rules.json`, `conditions.json`, `facts.json` | правила, іменовані умови, словник фактів |
| `…/identities.json` | усі відомі ID і тип, на який кожен веде |
| `…/constraints.json` | суперечності профілю, взаємовиключення, заміни |
| `…/assemblies.json`, `duplicate_decisions.json` | склад агрегатів за ID; рішення щодо дублікатів |
| `…/profiles/` | вісім контрольних авто з доказом кожного факту |

## Правила

* `requires`: необхідна умова. `false` виключає тип.
* `present`: достатня умова. `true` включає тип. Якщо її немає, тип ніколи не включається автоматично.
* `placement`: місця й кількість. Якщо бракує хоча б одного факту, кількість порожня.
* Логіка тризначна. Невідомий факт дає «невизначено», а не «ні».
* Джерела підтверджують або додають типи. Конструктивно визначений тип вони не видаляють; суперечність іде в `warnings`.
* Невизначені типи не входять до покриття.

## Докази фактів

`vehicle_record` (запис про модифікацію), `reference_profile` (профіль моделі), `regulation` (норма) вважаються документованими. `model_knowledge` (загальновідома будова моделі) і `given` (заданий профіль) рахуються окремо як неперевірені.

## Зміна даних

Правила й типи змінюються в JSON, а не в коді. Прийнятий ID не змінюється і не видаляється: запис може лише отримати `resolves_to`. Після зміни запустіть тести.
