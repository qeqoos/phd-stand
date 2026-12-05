# Аналізатор 0.2.2: RQ2 «спільний кеш» — звірка з ручним розбором і 0.2.1

Виконано 05.12.2026. Стенд `phd-stand` (база — коміт e96edb8, 0.2.1; зміни 0.2.2 ще не закомічено).
Прогін: `results/corpus-20261124-ecosystems-n5000/analysis-s2-v022-20261205/`.
Опис правил і меж — `analyzer/README.md`, розділ «0.2.2».

**Важливо: 10 пар ручного розбору (`README.md` цього каталогу) + pkgr, capsize використано для налаштування правил 0.2.2. Збіг нижче — post hoc, не незалежна оцінка точності.**

## 1. Прогін і відтворюваність

```
python3 analyzer/analyze_workflows.py results/corpus-20261124-ecosystems-n5000 --resolve-refs --stage2 \
  --netcache results/corpus-20261124-ecosystems-n5000/netcache-20261128 \
  --out results/corpus-20261124-ecosystems-n5000/analysis-s2-v022-20261205
```

Аргументи — як у 0.2.1 (у `run.log` 0.2.1 команди немає; відновлено за `analyzer/README.md` і `summary.json` → `netcache`). `refs_cache.json` скопійовано з `analysis-s2-v1fix2-20261130/` перед запуском. Тривалість 119 с.

Мережа (05.12.2026, 10:49–10:51 UTC):

- raw.githubusercontent: `raw_fetch` = hit 15 048, **fetch 0** — увесь вміст із `netcache-20261128/` (знімок 28.11 + 1 файл 05.12, як у 0.2.1); `index.jsonl` — 11 110 рядків до і після.
- `git ls-remote`: повторно опитано 2 репозиторії, що в кеші мали помилку (`actions-cool/issues-helper`, `vercel/gh-sts-action`, 10:51:29–33 UTC) — знову помилка; інших змін у `refs_cache.json` немає (232 записи).
- `--check-pins`: `git fetch` гілок/тегів для 28 SHA (кеш `netcache-20261128/git-refs/`); `pins_reachability.csv` ідентичний 0.2.1 (крім `checked_at`).

**Порівняння з 0.2.1** (`analyzer/compare_runs.py analysis-s2-v1fix2-20261130 analysis-s2-v022-20261205`): у всіх спільних колонках `workflows.csv` (78), `uses.csv` (37), `uses_nested.csv` (48), `repo_workflows.csv` (15), `run_net.csv`, `pins_reachability.csv` — **0 відмінних клітинок**, кількість рядків та сама; `summary.json` поза `rq2_*`, `generated`, `raw_fetch`, `analyzer_version`, `snapshot` — 0 відмінностей. Тобто ознаки RQ1 і решти RQ2 збігаються з 0.2.1 рядок у рядок. Нові колонки: 22 у `workflows.csv`, 5 у `repo_workflows.csv`.

Тести: `python3 -m unittest discover -s analyzer/tests` — 52 OK (33 старі + 19 нових: `RQ2Events`, `RQ2Keys`, `RQ2Platform`, `RQ2Reader`, `RQ2S2`, `RQ2Dedup` у `tests/test_stage2.py`).

## 2. Де в коді

| Правило | Код |
|---|---|
| 1. Режим платформи | `stage2.py`: `CACHE_RO_SINCE` (≈ р. 369), `build_time` / `attestation_path` (≈ 375–386), `_writable` (≈ 666); `cache-mode` писача — `RepoScanner._v022.cm_of` (≈ 798–830): job > workflow; для reusable — режим викликача, якщо явний, інакше викликаного (`expand.py`, `_cm_called`, ≈ 312) |
| 2. `if:` за `event_name` | `event_restriction`, `events_allowed` (≈ 444–490); ланцюжок умов `_conds` — `expand.py` ≈ 227 (крок composite), 310 (reusable), 324 (composite), 367 (рівень 0) |
| 3. Ключі | `norm_template`, `cache_spec`, `_key_compat`, `key_compat` (≈ 496–600) |
| 4. Привілеї читача | `reader_specs` (≈ 832) — job ∈ `publish_jobs_expanded` |
| 5. S2 | `s2_job_flags` (≈ 616) |
| Зведення | `rq2_v022` (≈ 671), `repo_columns` (≈ 838) |
| 6. Дедуплікація | `summarize.share_rq2`, `wilson` (≈ 1113–1170) |

## 3. Звірка з ручним розбором (post hoc)

Значення колонок однакові для всіх пакетів того самого коміту (перевірено). «—» — не застосовно.

| # | Пара «писач → читач» (коміти, пакети) | Очікувано: рівень; режим на дату збірки | `if` | `keys` | читач | `effective` | `s2_struct` / `s2` | Збіг |
|---|---|---|---|---|---|---|---|---|
| 1 | babel `agent-scan.yml` → `ensure-npm-packages-exist` (`b68b1cb` ×49, `b71c35a` ×4, `6c04ce8` ×1 — до 26.06; решта — після) | S0 (ключі/path); до зміни — rw | 1 | **0** (`agentscan-cache-<actor>`, `.agentscan-cache` ≠ setup-node yarn) | — | 0 | 0 / 0 | ✓ |
| 2 | babel `backport-7x.lock.yml` (`agent`, `backport`) → `ensure-npm-packages-exist` (`954e0ce` ×24, `f349760` ×12, `c2e6b07` ×3, `541bdc8` ×2, `0553104` ×1) | **S1**, читач непривілейований; після — ro | 1 | **1** (setup-node yarn ↔ setup-node yarn, definite) | nonpriv | 0 (ro, `cache-mode` немає) | **1** (`agent_shell`) / 0 | ✓ за `keys`/читачем; **розбіжність S2** — див. нижче |
| 3 | babel `test262-cache.yml` (`954e0ce`) | S0; після, але **`cache-mode: write`** | 1 | 0 (ключі `test262-7.x-…`) | — | 0 | 0 / 0 | ✓; `cache_mode_decl = save-7x-cache:write` розпізнано, `rq2_sc_rule_platform` = 1 |
| 4 | react-native `analyze-pr.yml`, `api-changes.yml` → publish-job'и (`c30b7f8` ×15) | **S1**, читає publish-job; після — ro | 1 | **1** | nonpriv; publish | 0 | 0 / 0 | ✓ |
| 5 | expo `issue-triage.yml` → `publish-packages.yml` (`f5f64f9`, `1c34584` + 4 коміти) | S0 (`if: github.event_name == 'issues'`) | **0** | — | — | 0 | 0 / 0 | ✓ |
| 6 | typescript-eslint `slop-detection.yml` → `prepare-install` (`dccfeb9` ×11) | S0 (ключі) | 1 | **0** | — | 0 | 0 / 0 | ✓ |
| 7 | storybook `agent-scan.yml` → `setup-node-and-install` (`c36ce0d` ×10, `dda1a4b` ×1) | S0 (ключі) | 1 | **0** | — | 0 | 0 / 0 | ✓ |
| 8 | vuejs/core `size-report.yml` → `test` (через `needs`) (`7de9e41` ×10) | **S1**, читач непривілейований | 1 | **1** | nonpriv | 0 | 0 / 0 | ✓ (`keys_publish_reader` = 0: publish-job `release` кешу не читає) |
| 9 | react `runtime_commit_artifacts.yml` → `runtime_release_from_ci.yml` (`61aa00d` ×4, `1d34f91` ×4) | S0 (префікси й path) | 1 | **0** | — | 0 | **1** / 0 | ✓ для пари; `s2_struct` дає інший файл — див. нижче |
| 10 | dd-trace `team-freeze-guard.yml` → `DataDog/team-freeze-guard@d972736` (`2ddeacc` ×1) | S0 (`if:` у кроці composite) | **0** | — | — | 0 | 0 / 0 | ✓ (події запису = {push, schedule, workflow_dispatch}) |
| + | un-ts/pkgr `pkg-size.yml` → `release` (`6e1c726`, Rekor 28.05.2026) | **S1**, до зміни — rw | 1 | 1 | publish | **1** | 0 / 0 | ✓ |
| + | seek-oss/capsize `chromatic.yml` → `release`, `snapshot` (`e3b3714`, 12.06.2026) | **S1**, до зміни — rw | 1 | 1 | publish | **1** | 0 / 0 | ✓ |
| — | typescript-eslint `release.yml` (самопара) | не рахується | — | — | — | — | — | ✓ виключено, як і в 0.2.1 |

Підсумок на вибірці налаштування: `keys` = 1 рівно для трьох S1-репозиторіїв ручного розбору (babel-backport, react-native, vuejs/core) і 0 для п'яти S0 — 8/8; `effective` = 1 рівно для pkgr і capsize (S1, зібрані до 26.06) — 10/10 з урахуванням двох «живих» комітів. Режим на дату збірки збігається з ручним підрахунком: struct до 26.06 — 56 пакетів (babel ×54 на 3 комітах, pkgr, capsize), після — 132.

**Розбіжності S2 (не виправлялися — це межа визначення):**

- *babel backport-7x, job `agent`*: gh-aw / Copilot з `--allow-all-tools` на `pull_request_target` (рядок 1027 `evidence/babel_babel__954e0ce395__backport-7x.lock.yml`), той самий job пише кеш setup-node yarn (р. 560–562). Ручний розбір — S1: агент обробляє текст PR, але не виконує код PR. Аналізатор свідомо трактує «агент із shell на ненадійній події» як S2-підтип (шаблон Clinejection: prompt injection → довільна команда → запис кешу). Тобто `agent_shell` — проксі можливості виконання, а не доказ виконання чужого коду. На дату збірки (усі 42 пакети — після 26.06, `cache-mode` немає) токен read-only → `s2` = 0.
- *react*: `s2_struct` дає не пара №9, а інший файл репозиторію, `runtime_sizebot_comment.yml` (`workflow_run`, `if: workflow_run.event == 'pull_request'`): `actions/download-artifact@v4` без `path` (у корінь робочої копії), далі `run: node ./scripts/sizebot/render-comment.js`. Артефакт PR-прогону може перезаписати виконуваний скрипт — класичний шаблон отруєння артефакту; вміст артефакту не перевірявся. Job кешу не пише; `s2` = 0 (збірки після 26.06).

## 4. 0.2.1 → 0.2.2: усі `rq2_*`

Унікальні workflow: n = 746 sha256 (правило «any»); (repo, commit, path): n = 980; пакети: n = 1843. Вілсон 95 %.

| Ознака | 0.2.1, унік. (перший рядок) | 0.2.2, унік. sha256 «any» | 0.2.2, (repo, commit, path) | Пакети |
|---|---|---|---|---|
| `rq2_shared_cache_definite` = `_struct` (аліас) | 30 — 4.0 [2.8; 5.7] | 31 — 4.2 [2.9; 5.8] | 39 — 4.0 [2.9; 5.4] | 188 — 10.2 [8.9; 11.7] |
| `rq2_shared_cache_possible` (аліас) | 30 — 4.0 | 31 — 4.2 [2.9; 5.8] | 39 — 4.0 | 188 — 10.2 |
| *окремі правила поверх struct:* | | | | |
| `rq2_sc_rule_if` (2) | — | 25 — 3.4 [2.3; 4.9] | 32 — 3.3 | 174 — 9.4 [8.2; 10.9] |
| `rq2_sc_rule_keys` (3) | — | 21 — 2.8 [1.8; 4.3] | 24 — 2.4 | 95 — 5.2 [4.2; 6.3] |
| `rq2_sc_rule_platform` (1) | — | 5 — 0.7 [0.3; 1.6] | 6 — 0.6 | 80 — 4.3 [3.5; 5.4] |
| `rq2_sc_rule_reader` (4) | — | 25 — 3.4 [2.3; 4.9] | 29 — 3.0 | 81 — 4.4 [3.6; 5.4] |
| *кумулятивно:* | | | | |
| `rq2_shared_cache_keys` (2+3) | — | **16 — 2.1 [1.3; 3.5]** | 18 — 1.8 | **82 — 4.4 [3.6; 5.5]** |
| `rq2_shared_cache_keys_possible` | — | 18 — 2.4 [1.5; 3.8] | 20 — 2.0 | 85 — 4.6 [3.7; 5.7] |
| `rq2_shared_cache_keys_publish_reader` (2+3+4) | — | 11 — 1.5 [0.8; 2.6] | 12 — 1.2 | 30 — 1.6 [1.1; 2.3] |
| `rq2_shared_cache_effective` (2+3+1) | — | **2 — 0.3 [0.1; 1.0]** | 2 — 0.2 | **2 — 0.1 [0.0; 0.4]** |
| `rq2_shared_cache_effective_possible` | — | 2 — 0.3 | 2 — 0.2 | 2 — 0.1 |
| `rq2_shared_cache_publish_reader` (+4) | — | 2 — 0.3 [0.1; 1.0] | 2 — 0.2 | 2 — 0.1 [0.0; 0.4] |
| `rq2_shared_cache_s2_struct` | — | 17 — 2.3 [1.4; 3.6] | 20 — 2.0 | 73 — 4.0 [3.2; 5.0] |
| `rq2_shared_cache_s2` | — | **0 — 0.0 [0.0; 0.5]** | 0 | **0 — 0.0 [0.0; 0.2]** |
| `rq2_shared_cache_s2_writer` | — | 0 | 0 | 0 |
| `rq2_s2_checkout_head` | — | 9 — 1.2 [0.6; 2.3] | 10 | 15 — 0.8 |
| `rq2_s2_run_artifact` | — | 2 — 0.3 [0.1; 1.0] | 3 | 14 — 0.8 |
| `rq2_s2_agent_shell` | — | 6 — 0.8 [0.4; 1.7] | 7 | 44 — 2.4 |

Репозиторії: struct 21 → `if` 19 → `keys` 11 (babel 42 пак., react-native 15, vuejs/core 10, cloudflare/workers-sdk 4, earendil-works/pi 4, bruits/satteri 2, uuidjs/uuid, lucide, un-ts/pkgr, swagger-ui, capsize — по 1) → `effective` 2 (pkgr, capsize).

Розклад:

- **`if:`** виключає лише 2 файли-писачі (expo `issue-triage.yml`, dd-trace `team-freeze-guard.yml`): з 64 рядків `repo_workflows.csv` «ненадійний файл пише кеш» 57 можуть писати за ненадійної події (`files_untrusted_cache_write_untrusted_ev`). −14 пакетів.
- **Ключі** — найсильніший фільтр поза режимом платформи: 188 → 95 пакетів; разом з `if:` — 82. Основне — `agentscan-cache-<actor>` / slop-detection (babel −55 пакетів, typescript-eslint, storybook) і різні префікси (react).
- **Режим платформи** сам по собі: 188 → 80 пакетів (babel 78 — до 26.06 або `test262-cache` з `cache-mode: write`; pkgr; capsize). У поєднанні з ключами лишаються тільки pkgr і capsize (Rekor 28.05 і 12.06.2026).
- **Читач:** серед 82 пакетів `keys` — 52 лише непривілейований читач (babel, vuejs/core), 16 обидва, 14 лише publish-job.
- **Явний `cache-mode`** у корпусі (усі 6 794 файли репозиторіїв): 19 файлів у 7 репозиторіях; `write` — лише babel `test262-cache.yml` (job `save-7x-cache`), решта — `read`/`none` (47ng/nuqs, electron, sass, reanimated, smol-toml).

**Чутливість до дати** (`build_near_cache_ro_change`, ±2 доби від 26.06): 14 пакетів корпусу; зі struct — 1 (`@babel/plugin-syntax-typescript`, Rekor 27.06.2026 08:04 UTC, `keys` = 0); з `keys` — 0. Зсув порогу на ±2 доби `effective` не змінює. Пакетів без `integratedTime` — 0.

## 5. Дедуплікація: що в статтю

0.2.1 рахувала унікальні як «перший рядок на sha256», а ознака залежить від стану репозиторію й дати збірки (babel `release.yml` `fdf487ab…` — True на одних комітах, False на інших), тож результат залежав від порядку рядків (30 проти 31). У 0.2.2 `summary.json` містить три варіанти: `n_unique` (як 0.2.1, для порівняння), `n_unique_any` (sha256 True, якщо True хоч для одного пакета/коміту), `n_rcp` (за (repo, commit, path)).

**Для статті — `n_unique_any` за sha256** (n = 746): одиниця та сама, що в решті таблиць RQ1/RQ2 (унікальний workflow), а «any» відповідає питанню «чи існує реліз із цього workflow, для якого передумова виконується» і не залежить від порядку. `n_rcp` (n = 980) — чутливість: частки відрізняються ≤ 0.4 п. п. Поруч завжди — частка на пакет (n = 1843), бо ознака залежить від дати збірки.

## 6. S2: що спрацювало і межі

`s2_struct` (без режиму платформи) — 20 файлів із ненадійним тригером у 10 репозиторіях, чий реліз читає кеш (73 пакети, усі зібрані після 26.06). За умовами `if:` job-ів (без адюдикації):

- PR-автор обмежений `dependabot[bot]` і/або тим самим репозиторієм — 6 файлів (anza-xyz/kit, cloudflare/workers-sdk ×2, lovell/colour, recharts, rexxars/eventsource-parser): зовнішнього автора за умовою немає (з точністю до відомих обходів перевірки актора);
- `workflow_run` від push/релізних комітів (better-auth, ts-jest, mongodb-js/devtools-shared, rspack) — head = довірений код;
- гейт міткою мейнтейнера (uuidjs/uuid `safe to test`), шлях з approval (aws-cdk-cli `integ.yml`), `refs/pull/N/merge` (cloudflare/workerd), `gh pr checkout` (Effect `release-queue.yml`), `git fetch …/pull/N/head` (workers-sdk `codeowners.yml`, ймовірно лише як дані);
- артефакт у корінь робочої копії + запуск скриптів (react `runtime_sizebot_comment.yml`, module-federation `bundle-size-comment.yml`);
- агент із shell: babel backport-7x (`--allow-all-tools`), reanimated `argent-cloud-pr-verify.yml` (`--allowedTools "…,Bash(npm view:*)"` — Bash обмежений однією командою).

Отже `s2_struct` — шумна верхня оцінка (гейти на автора не моделюються, вміст викликаних composite/reusable не скануються, евристики артефактів неповні). Висновок `s2` = 0 від цього не залежить: усі 73 пакети зібрано після 26.06, а жоден із цих job не оголошує `cache-mode: write|write-only`.

## 7. Межі й загрози валідності 0.2.2

- Правила налаштовано на тих самих 10 парах + pkgr/capsize (post hoc); для незалежної оцінки потрібна вибірка інших пар, напр. з 11 репозиторіїв `keys`, не розібраних вручну (cloudflare/workers-sdk, earendil-works/pi, bruits/satteri, uuidjs/uuid, lucide, swagger-ui).
- Писачі беруться з дерева **на коміті релізу**; реально кеш пишуть прогони на default branch у свій час, з версією файла на той момент. Не моделюються наявність записів у кеші, витіснення (7 днів / 10 ГБ) і час між записом і читанням.
- Час збірки = мінімальний `integratedTime` Rekor (підпис — наприкінці збірки; різниця — хвилини, порівняно з ±2 добами незначна).
- Ключі: ОС/архітектура runner-а не порівнюються; формат ключів `pnpm/action-setup`/`pnpm/setup` не звірено з `dist` (між ними — possible); інші actions — лише за сімейством.
- `UNTRUSTED_TRIGGERS` лишився {`pull_request_target`, `workflow_run`}; `issues`, `issue_comment`, `discussion` тощо платформа теж вважає ненадійними, але для 0.2.2 визначення не розширювалося (вимога збігу з 0.2.1). `pull_request_target` до не-default base-гілки трактується як область default branch.
- `if:`: розпізнаються лише явні переліки подій у кон'юнкції; `!contains(…)`, `!=`, умови на `github.actor`/мітки не обмежують (консервативно в бік спрацювання).
